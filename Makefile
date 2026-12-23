# Dalston Makefile
#
# Simplifies common development and deployment commands.
# Run `make help` to see all available targets.

.PHONY: help dev dev-minimal dev-gpu dev-riva dev-observability stop logs logs-all ps \
        build-cpu build-gpu build-engine deploy-web \
        aws-start aws-stop aws-logs \
        health clean clean-local validate docs-check test lint test-openai-sdk-live \
        test-elevenlabs-sdk-live test-e2e runtime-freshness runtime-freshness-required \
        sync-test-stack docker-gc-soft docker-gc-hard docker-gc-auto \
        install-hooks first-run-smoke build-packages release-smoke build-lite \
        run-lite lite-image-smoke

# Python interpreter used for pytest-driven targets.
# Prefer local virtualenv when present for consistent dependency resolution.
PYTHON_TEST ?= $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3.12; fi)
PYTEST_CMD = $(PYTHON_TEST) -m pytest

# Default target
help:
	@echo "Dalston Development Commands"
	@echo ""
	@echo "Local Development:"
	@echo "  make dev             - Start full local stack (postgres, redis, minio, gateway, orchestrator, CPU engines)"
	@echo "  make dev-minimal     - Start minimal stack (infra + gateway + orchestrator + prepare/transcribe/align)"
	@echo "  make dev-gpu         - Start with GPU engines (layers docker-compose.gpu.yml)"
	@echo "  make dev-riva        - Start with Riva NIM engines (requires NVIDIA GPU)"
	@echo "  make dev-observability - Start with monitoring stack (jaeger, prometheus, grafana)"
	@echo "  make stop            - Stop all services"
	@echo "  make logs            - Follow gateway logs"
	@echo "  make logs-all        - Follow all service logs"
	@echo "  make ps              - Show running services"
	@echo ""
	@echo "Building:"
	@echo "  make build-cpu       - Build all engine images (CPU)"
	@echo "  make build-gpu       - Build all engine images (GPU/CUDA)"
	@echo "  make build-engine ENGINE=<name> - Build a specific engine"
	@echo "  make build-bases     - Build all base images (CPU)"
	@echo "  make build-bases-gpu - Build all base images (GPU/CUDA)"
	@echo "  make deploy-web      - Rebuild gateway with latest web console changes"
	@echo ""
	@echo "GHCR & AWS Deployment:"
	@echo "  make ghcr-login      - Login to GHCR"
	@echo "  make push-ghcr       - Build and push all images to GHCR"
	@echo "  make push-ghcr-cpu   - Build and push CPU service images only"
	@echo "  make push-ghcr-gpu   - Build and push GPU engine images only"
	@echo "  make aws-start       - Start on AWS with local infra + GPU"
	@echo "  make aws-stop        - Stop AWS services"
	@echo "  make aws-logs        - Follow logs on AWS"
	@echo ""
	@echo "Testing & Validation:"
	@echo "  make test            - Run all tests"
	@echo "  make test-e2e        - Run e2e suite with freshness + GC guards"
	@echo "  make test-openai-sdk-live - Run live OpenAI SDK parity tests (requires DALSTON_API_KEY)"
	@echo "  make test-elevenlabs-sdk-live - Run live ElevenLabs SDK parity tests (requires DALSTON_API_KEY)"
	@echo "  make runtime-freshness - Check running container revision freshness"
	@echo "  make sync-test-stack - Rebuild currently running services with current git revision"
	@echo "  make docker-gc-auto  - Docker GC with soft/hard auto escalation"
	@echo "  make first-run-smoke - Clean install + README first command, real model"
	@echo "  make build-packages  - Build the three Python packages into dist/"
	@echo "  make release-smoke   - Install built wheels in a clean venv and transcribe"
	@echo "  make build-lite      - Build the single-container lite image"
	@echo "  make run-lite        - Run the lite image on port 8000"
	@echo "  make lite-image-smoke - Build the lite image and transcribe through it"
	@echo "  make lint            - Run linters (ruff, mypy)"
	@echo "  make validate        - Validate compose configurations"
	@echo "  make docs-check      - Validate docs against OpenAPI, CLI, links, snippets, and generated config"
	@echo "  make health          - Check service health"
	@echo ""
	@echo "Utilities:"
	@echo "  make install-hooks   - Install git hooks (pre-push checks)"
	@echo "  make clean           - Remove stopped containers and unused images"
	@echo "  make clean-local     - Kill local Python processes (orchestrator, gateway)"

# ============================================================
# LOCAL DEVELOPMENT
# ============================================================

# Kill local Python processes that would conflict with Docker services
# This prevents zombie processes from previous sessions stealing Redis events
clean-local:
	@echo "Killing local dalston processes..."
	@pkill -f "dalston\.orchestrator" 2>/dev/null || true
	@pkill -f "dalston\.gateway" 2>/dev/null || true
	@echo "Done."

install-hooks:
	@echo "Installing git hooks..."
	@cp hooks/pre-push .git/hooks/pre-push
	@chmod +x .git/hooks/pre-push
	@pre-commit install
	@echo "✓ Git hooks installed."

# Start full local stack with all CPU engines
dev: clean-local
	@DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) \
		docker compose --profile local-infra --profile local-object-storage up -d --build

# Start minimal stack for quick iteration
dev-minimal: clean-local
	@DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) \
		docker compose --profile local-infra --profile local-object-storage up -d --build \
		gateway orchestrator \
		stt-prepare stt-transcribe-faster-whisper stt-align-phoneme

# Start with GPU engines (layers docker-compose.gpu.yml for CUDA builds + GPU resources)
dev-gpu: clean-local
	@DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) \
		docker compose -f docker-compose.yml -f docker-compose.gpu.yml \
		--profile local-infra --profile local-object-storage --profile gpu up -d --build

# Start with Riva NIM engines (requires NVIDIA GPU for NIM sidecar)
dev-riva: clean-local
	@DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) \
		docker compose --profile local-infra --profile local-object-storage --profile riva up -d --build

# Start with observability stack (jaeger, prometheus, grafana)
dev-observability:
	@DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) \
		docker compose --profile local-infra --profile local-object-storage --profile observability up -d

# Stop all services (all profiles)
stop:
	docker compose --profile local-infra --profile local-object-storage --profile gpu --profile riva --profile observability --profile nemo-msdd down

# Follow gateway logs
logs:
	docker compose logs -f gateway

# Follow all service logs
logs-all:
	docker compose logs -f

# Show running services
ps:
	docker compose ps

# ============================================================
# BUILDING
# ============================================================

# Build all base images (CPU — for local dev)
build-bases:
	docker build -f docker/Dockerfile.base-engine -t dalston/base-engine:latest .
	docker build -f docker/Dockerfile.base-onnx -t dalston/base-onnx:latest .
	docker build -f docker/Dockerfile.base-pyannote -t dalston/base-pyannote:latest .
	docker build -f docker/Dockerfile.base-pytorch -t dalston/base-pytorch:latest .
	docker build -f docker/Dockerfile.base-nemo -t dalston/base-nemo:latest .
	# NeMo 2.7 variant: only nemo-msdd uses it (NeuralDiarizer was removed in NeMo 3.0)
	docker build --build-arg NEMO_SPEC=">=2.7.3,<2.8.0" --build-arg TORCH_VERSION=2.13.0 -f docker/Dockerfile.base-nemo -t dalston/base-nemo-2.7:latest .

# Build all base images (GPU/CUDA — for AWS deployment)
build-bases-gpu:
	docker build -f docker/Dockerfile.base-engine -t dalston/base-engine:latest .
	docker build --build-arg DEVICE=cuda -f docker/Dockerfile.base-onnx -t dalston/base-onnx:latest .
	docker build --build-arg DEVICE=cuda -f docker/Dockerfile.base-pyannote -t dalston/base-pyannote:latest .
	docker build --build-arg DEVICE=cuda -f docker/Dockerfile.base-pytorch -t dalston/base-pytorch:latest .
	docker build --build-arg DEVICE=cuda -f docker/Dockerfile.base-nemo -t dalston/base-nemo:latest .
	docker build --build-arg DEVICE=cuda --build-arg NEMO_SPEC=">=2.7.3,<2.8.0" --build-arg TORCH_VERSION=2.13.0 -f docker/Dockerfile.base-nemo -t dalston/base-nemo-2.7:latest .

# Build all engine images (CPU — default)
build-cpu: build-bases
	docker compose build

# Build all engine images (GPU/CUDA — layers docker-compose.gpu.yml)
build-gpu:
	docker compose -f docker-compose.yml -f docker-compose.gpu.yml --profile gpu build

# Build a specific engine
# Usage: make build-engine ENGINE=stt-transcribe-faster-whisper
build-engine:
ifndef ENGINE
	$(error ENGINE is required. Usage: make build-engine ENGINE=<service-name>)
endif
	docker compose build $(ENGINE)

# Rebuild and restart a specific engine
# Usage: make rebuild ENGINE=stt-transcribe-faster-whisper
rebuild:
ifndef ENGINE
	$(error ENGINE is required. Usage: make rebuild ENGINE=<service-name>)
endif
	@DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) \
		docker compose up -d --build $(ENGINE)

# Rebuild gateway with latest web console changes
deploy-web:
	docker compose build gateway
	@DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) \
		docker compose up -d gateway

# ============================================================
# GHCR BUILD & PUSH
# ============================================================

GHCR_REGISTRY ?= ghcr.io/$(shell git remote get-url origin | sed -E 's|.*[:/]([^/]+/[^.]+)(\.git)?$$|\1|' | tr '[:upper:]' '[:lower:]')
IMAGE_TAG ?= latest

# Login to GHCR (requires GITHUB_TOKEN or gh CLI auth)
ghcr-login:
	@echo $(GITHUB_TOKEN) | docker login ghcr.io -u $(GITHUB_USER) --password-stdin

# Build and push all images to GHCR (CPU services + GPU engines)
push-ghcr: push-ghcr-gateway push-ghcr-orchestrator push-ghcr-prepare push-ghcr-onnx push-ghcr-pyannote
	@echo "All images pushed to GHCR."

# Build and push only CPU service images
push-ghcr-cpu: push-ghcr-gateway push-ghcr-orchestrator push-ghcr-prepare
	@echo "CPU images pushed to GHCR."

# Build and push only GPU engine images (requires base images built with DEVICE=cuda)
push-ghcr-gpu: push-ghcr-onnx push-ghcr-pyannote
	@echo "GPU engine images pushed to GHCR."

# Build and push gateway
push-ghcr-gateway: ghcr-login
	docker build -f docker/Dockerfile.gateway -t $(GHCR_REGISTRY)/gateway:$(IMAGE_TAG) .
	docker push $(GHCR_REGISTRY)/gateway:$(IMAGE_TAG)

# Build and push orchestrator
push-ghcr-orchestrator: ghcr-login
	docker build -f docker/Dockerfile.orchestrator -t $(GHCR_REGISTRY)/orchestrator:$(IMAGE_TAG) .
	docker push $(GHCR_REGISTRY)/orchestrator:$(IMAGE_TAG)

# Build and push stt-prepare (requires base-engine)
push-ghcr-prepare: ghcr-login
	docker build -f docker/Dockerfile.base-engine -t dalston/base-engine:latest .
	docker build -f engines/stt-prepare/audio-prepare/Dockerfile -t $(GHCR_REGISTRY)/stt-prepare:$(IMAGE_TAG) .
	docker push $(GHCR_REGISTRY)/stt-prepare:$(IMAGE_TAG)

# Build and push ONNX engine (requires base-onnx built with DEVICE=cuda)
push-ghcr-onnx: ghcr-login
	docker build -f engines/stt-transcribe/onnx/Dockerfile -t $(GHCR_REGISTRY)/stt-onnx:$(IMAGE_TAG) .
	docker push $(GHCR_REGISTRY)/stt-onnx:$(IMAGE_TAG)

# Build and push pyannote engine (requires base-pyannote built with DEVICE=cuda)
push-ghcr-pyannote: ghcr-login
	docker build -f engines/stt-diarize/pyannote-4.0/Dockerfile -t $(GHCR_REGISTRY)/stt-diarize-pyannote:$(IMAGE_TAG) .
	docker push $(GHCR_REGISTRY)/stt-diarize-pyannote:$(IMAGE_TAG)

# ============================================================
# AWS DEPLOYMENT
# ============================================================

# Start on AWS with local infra + GPU
aws-start:
	@DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) \
		docker compose -f docker-compose.yml -f docker-compose.gpu.yml -f infra/docker/docker-compose.aws.yml \
		--env-file .env.aws \
		--profile local-infra --profile gpu up -d

# Stop AWS services
aws-stop:
	docker compose -f docker-compose.yml -f docker-compose.gpu.yml -f infra/docker/docker-compose.aws.yml \
		--env-file .env.aws \
		--profile local-infra --profile gpu down

# Follow logs on AWS
aws-logs:
	docker compose -f docker-compose.yml -f docker-compose.gpu.yml -f infra/docker/docker-compose.aws.yml \
		--env-file .env.aws logs -f

# Show AWS service status
aws-ps:
	docker compose -f docker-compose.yml -f docker-compose.gpu.yml -f infra/docker/docker-compose.aws.yml \
		--env-file .env.aws ps

# ============================================================
# TESTING & VALIDATION
# ============================================================

# Run all tests
test:
	$(PYTEST_CMD)

# Run the README first command in a fresh virtualenv with a real model (M106)
first-run-smoke:
	scripts/first_run_smoke.sh

# Build sdist + wheel for dalston, dalston-sdk and dalston-cli into dist/ (M107)
build-packages:
	python3 scripts/check_versions.py
	scripts/build_packages.sh dist

# Install the built wheels into a clean venv and transcribe, outside the repo
release-smoke: build-packages
	SMOKE_WHEEL_DIR=dist scripts/first_run_smoke.sh

# Build the single-container lite image (CPU)
build-lite:
	docker build -f docker/Dockerfile.lite -t dalston:lite .

# Run the lite image on port 8000 with a named data volume
run-lite:
	docker run --rm -p 8000:8000 -v dalston-lite-data:/data dalston:lite

# Build the lite image and transcribe one file through it
lite-image-smoke: build-lite
	scripts/lite_image_smoke.sh dalston:lite

# Run end-to-end suite with runtime freshness and disk guards
test-e2e: runtime-freshness-required docker-gc-auto
	$(PYTEST_CMD) -m e2e tests/e2e

# Run persisted live OpenAI SDK compatibility tests (M61)
# Requires DALSTON_API_KEY. Optional: DALSTON_OPENAI_BASE_URL
test-openai-sdk-live: runtime-freshness-required docker-gc-auto
	@if [ -z "$$DALSTON_API_KEY" ]; then \
		echo "DALSTON_API_KEY is required"; \
		exit 1; \
	fi
	@DALSTON_OPENAI_BASE_URL=$${DALSTON_OPENAI_BASE_URL:-http://127.0.0.1:8000/v1} \
		$(PYTEST_CMD) -q tests/integration/test_openai_sdk_contract.py
	@DALSTON_OPENAI_BASE_URL=$${DALSTON_OPENAI_BASE_URL:-http://127.0.0.1:8000/v1} \
		$(PYTEST_CMD) -q -m e2e tests/e2e/test_openai_sdk.py

# Run persisted live ElevenLabs SDK compatibility tests (M62)
# Requires DALSTON_API_KEY. Optional: DALSTON_ELEVENLABS_BASE_URL
test-elevenlabs-sdk-live: runtime-freshness-required docker-gc-auto
	@if [ -z "$$DALSTON_API_KEY" ]; then \
		echo "DALSTON_API_KEY is required"; \
		exit 1; \
	fi
	@DALSTON_ELEVENLABS_BASE_URL=$${DALSTON_ELEVENLABS_BASE_URL:-http://127.0.0.1:8000} \
		$(PYTEST_CMD) -q tests/integration/test_elevenlabs_sdk_contract.py
	@DALSTON_ELEVENLABS_BASE_URL=$${DALSTON_ELEVENLABS_BASE_URL:-http://127.0.0.1:8000} \
		$(PYTEST_CMD) -q -m e2e tests/e2e/test_elevenlabs_sdk.py

# Run tests with coverage
test-cov:
	$(PYTEST_CMD) --cov=dalston --cov-report=html

# Run linters
lint:
	ruff check dalston/ engines/ tests/
	mypy dalston/

# Format code
fmt:
	ruff format dalston/ engines/ tests/
	ruff check --fix dalston/ engines/ tests/

# Validate compose configurations
validate:
	@echo "Validating base compose..."
	@docker compose config > /dev/null
	@echo "Validating local-infra profile..."
	@docker compose --profile local-infra config > /dev/null
	@echo "Validating local-object-storage profile..."
	@docker compose --profile local-object-storage config > /dev/null
	@echo "Validating gpu override..."
	@docker compose -f docker-compose.yml -f docker-compose.gpu.yml config > /dev/null
	@echo "Validating gpu override + gpu profile..."
	@docker compose -f docker-compose.yml -f docker-compose.gpu.yml --profile gpu config > /dev/null
	@echo "Validating riva profile..."
	@docker compose --profile riva config > /dev/null
	@echo "Validating AWS override..."
	@S3_BUCKET=test AWS_REGION=eu-west-2 docker compose -f docker-compose.yml -f docker-compose.gpu.yml -f infra/docker/docker-compose.aws.yml config > /dev/null
	@echo "Checking log rotation and tmpfs on services..."
	@docker compose config --format json 2>/dev/null | python3 -c "import json,sys;c=json.load(sys.stdin);skip={'minio-init'};svcs=[(n,s) for n,s in c.get('services',{}).items() if n not in skip and s.get('restart')];no_log=[n for n,s in svcs if 'max-size' not in (s.get('logging',{}).get('options',{}))];no_tmp=[n for n,s in svcs if s.get('environment',{}).get('DALSTON_ENGINE_ID') and not s.get('tmpfs')];[print(f'  WARN: {n} missing logging rotation (logging: *default-logging)') for n in sorted(no_log)];[print(f'  WARN: {n} missing tmpfs mount (tmpfs: /tmp:size=2g)') for n in sorted(no_tmp)];sys.exit(1) if no_log or no_tmp else None" || { echo "FAIL: fix warnings above in docker-compose.yml"; exit 1; }
	@echo "All compose configurations valid"

# Validate generated and executable user documentation
docs-check:
	$(PYTHON_TEST) scripts/generate_config_reference.py --check
	$(PYTHON_TEST) scripts/check_docs.py
	$(PYTHON_TEST) scripts/check_doc_snippets.py

# Check service health
health:
	@echo "=== Gateway ==="
	@curl -s http://localhost:8000/health 2>/dev/null | python -m json.tool || echo "Not running"
	@echo ""
	@echo "=== Redis ==="
	@docker compose exec -T redis redis-cli ping 2>/dev/null || echo "Not running"
	@echo ""
	@echo "=== Postgres ==="
	@docker compose exec -T postgres pg_isready 2>/dev/null || echo "Not running"
	@echo ""
	@echo "=== MinIO ==="
	@curl -s http://localhost:9000/minio/health/live 2>/dev/null && echo "OK" || echo "Not running"

# ============================================================
# UTILITIES
# ============================================================

# Runtime freshness checks for Docker stack
runtime-freshness:
	@scripts/check-runtime-freshness.sh

runtime-freshness-required:
	@scripts/check-runtime-freshness.sh --require-running

# Rebuild currently running services with current git revision marker
sync-test-stack:
	@services="$$(docker compose ps --status running --services | tr '\n' ' ' | xargs)"; \
	if [ -z "$$services" ]; then \
		echo "No running services found. Start stack first (for example: make dev-minimal)."; \
		exit 1; \
	fi; \
	echo "Rebuilding running services: $$services"; \
	DALSTON_RUNTIME_REVISION=$$(git rev-parse HEAD) docker compose up -d --build $$services

# Docker garbage collection modes
docker-gc-soft:
	@scripts/docker-gc.sh soft

docker-gc-hard:
	@scripts/docker-gc.sh hard

docker-gc-auto:
	@scripts/docker-gc.sh auto

# Remove stopped containers and unused images
clean:
	docker compose --profile local-infra --profile local-object-storage --profile gpu --profile riva --profile observability --profile nemo-msdd down --remove-orphans
	docker system prune -f

# Deep clean: remove all containers, images, and volumes (DESTROYS DATABASE)
clean-all:
	@echo "WARNING: This will destroy the Postgres database and all volumes!"
	@echo "Press Ctrl+C to abort, or wait 5 seconds to continue..."
	@sleep 5
	docker compose --profile local-infra --profile local-object-storage --profile gpu --profile riva --profile observability --profile nemo-msdd down --remove-orphans --volumes
	docker system prune -af --volumes

# Show queue depths
queues:
	@docker compose exec -T redis redis-cli KEYS "dalston:queue:*" 2>/dev/null | while read key; do \
		echo "$$key: $$(docker compose exec -T redis redis-cli LLEN $$key 2>/dev/null)"; \
	done || echo "Redis not running"

# Show system status
status:
	@curl -s http://localhost:8000/v1/system/status 2>/dev/null | python -m json.tool || echo "Gateway not running"
