// Job types (matching backend responses)
export type JobStatus = 'pending' | 'running' | 'completed' | 'failed' | 'cancelling' | 'cancelled'
export type TaskStatus = 'pending' | 'ready' | 'running' | 'completed' | 'failed' | 'skipped' | 'cancelled'

export interface Word {
  word: string
  start: number
  end: number
  confidence: number
  speaker?: string
}

export interface Segment {
  id: string
  start: number
  end: number
  text: string
  speaker?: string
  confidence: number
  words?: Word[]
}

export interface Speaker {
  id: string
  label: string
  sample_start?: number
  sample_end?: number
}

export interface JobSummary {
  id: string
  status: JobStatus
  display_name?: string
  created_at: string
  started_at?: string
  completed_at?: string
  progress?: number
  // Result stats (populated on completion)
  audio_duration_seconds?: number
  result_language_code?: string
  result_word_count?: number
  result_segment_count?: number
  result_speaker_count?: number
}

export interface RetentionInfo {
  mode: 'auto_delete' | 'keep' | 'none'
  hours?: number
  purge_after?: string
  purged_at?: string
}

export interface PIIEntity {
  entity_type: string
  category: string
  start_offset: number
  end_offset: number
  start_time: number
  end_time: number
  confidence: number
  speaker?: string
  redacted_value: string
  original_text?: string
}

export interface PIIInfo {
  enabled: boolean
  entities_detected?: number
  entity_summary?: Record<string, number>
  redacted_audio_available: boolean
}

export interface JobDetail extends JobSummary {
  error?: string
  current_stage?: string
  model?: string  // Transcription model ID (e.g., 'nemo-parakeet-tdt-0.6b')
  language_code?: string
  text?: string
  words?: Word[]
  segments?: Segment[]
  speakers?: Speaker[]
  retention?: RetentionInfo
  // PII detection results (M26)
  pii?: PIIInfo
  redacted_text?: string
  entities?: PIIEntity[]
  // Additional result stats
  result_character_count?: number
}

export interface JobListResponse {
  jobs: JobSummary[]
  cursor: string | null
  has_more: boolean
}

// Console-specific types (admin endpoints)
export interface ConsoleJobSummary {
  id: string
  status: JobStatus
  display_name?: string
  model?: string
  audio_uri?: string
  created_at: string
  started_at?: string
  completed_at?: string
  // Result stats (populated on completion)
  audio_duration_seconds?: number
  result_language_code?: string
  result_word_count?: number
  result_segment_count?: number
  result_speaker_count?: number
}

export interface ConsoleJobListResponse {
  jobs: ConsoleJobSummary[]
  cursor: string | null
  has_more: boolean
}

export interface ConsoleJobDetail {
  id: string
  status: JobStatus
  audio_uri?: string
  parameters?: Record<string, unknown>
  result?: Record<string, unknown>
  error?: string
  created_at: string
  started_at?: string
  completed_at?: string
}

// Task types
export interface Task {
  id: string
  stage: string
  engine_id: string
  status: TaskStatus
  required?: boolean
  dependencies: string[]
  ready_at?: string
  started_at?: string
  completed_at?: string
  wait_ms?: number
  duration_ms?: number
  retries?: number
  error?: string
}

export interface TaskListResponse {
  job_id: string
  tasks: Task[]
  /**
   * Total queue wait time across the pipeline as a union of per-task
   * [ready_at, started_at) intervals. Overlapping waits on different
   * engines are merged, so this is not the sum of per-task wait_ms.
   */
  total_wait_ms?: number | null
}

export interface TaskArtifact {
  task_id: string
  job_id: string
  stage: string
  engine_id: string
  status: TaskStatus
  required: boolean
  started_at?: string
  completed_at?: string
  duration_ms?: number
  retries: number
  max_retries: number
  error?: string
  dependencies: string[]
  request?: Record<string, unknown>
  response?: Record<string, unknown>
}

// Vocabulary boosting capability
export type VocabularyMethod = 'prompt_conditioning' | 'phrase_boosting' | 'word_boosting' | 'instruction' | 'none'

export interface VocabularySupportInfo {
  method: VocabularyMethod
  batch: boolean
  realtime: boolean
}

// Realtime types
export interface WorkerStatus {
  instance: string
  endpoint: string
  status: 'ready' | 'busy' | 'draining' | 'offline' | 'unhealthy'
  capacity: number
  active_sessions: number
  models: string[]  // M43: Currently loaded models (dynamic)
  engine_id?: string | null  // M43: Model engine_id (e.g., "faster-whisper")
  vocabulary_support?: VocabularySupportInfo | null
  interfaces: string[]
}

export interface CapacityInfo {
  total_capacity: number
  used_capacity: number
  available_capacity: number
  worker_count: number
  ready_workers: number
}

// Response from /v1/realtime/status (flat structure)
export interface RealtimeStatusResponse {
  status: 'ready' | 'at_capacity' | 'unavailable'
  total_capacity: number
  active_sessions: number
  available_capacity: number
  worker_count: number
  ready_workers: number
}

// Dashboard types (aggregated)
export interface SystemStatus {
  healthy: boolean
  version?: string
}

export interface BatchStats {
  running_jobs: number
  queued_jobs: number
  completed_today: number
  failed_today: number
}

export interface DashboardResponse {
  system: SystemStatus
  batch: BatchStats
  realtime: CapacityInfo
  recent_jobs: JobSummary[]
}

// Health check
export interface HealthResponse {
  status: string
  version?: string
}

// Audio URL response (for job audio download)
export interface AudioUrlResponse {
  url: string
  expires_in: number
  type: 'original' | 'redacted'
}

// Job stats (for dashboard)
export interface JobStatsResponse {
  running: number
  queued: number
  completed_today: number
  failed_today: number
}

// API Key types
export interface APIKey {
  id: string
  prefix: string
  name: string
  tenant_id: string
  scopes: string[]
  rate_limit: number | null
  created_at: string
  last_used_at: string | null
  expires_at: string
  is_current: boolean
  is_revoked: boolean
}

export interface APIKeyListResponse {
  keys: APIKey[]
  total: number
}

export interface CreateAPIKeyRequest {
  name: string
  scopes?: string[]
  rate_limit?: number | null
}

export interface APIKeyCreatedResponse {
  id: string
  key: string
  prefix: string
  name: string
  tenant_id: string
  scopes: string[]
  rate_limit: number | null
  created_at: string
  expires_at: string
}

// Engine types
export type EngineStatus = 'idle' | 'processing' | 'loading' | 'downloading' | 'error' | 'offline' | 'stale'

export interface BatchEngine {
  engine_id: string
  stage: string
  status: EngineStatus
  queue_depth: number
  processing: number
  interfaces: string[]
}

export interface EnginesResponse {
  batch_engines: BatchEngine[]
  realtime_engines: WorkerStatus[]
}

// Infrastructure topology types (M78)
export interface NodeEngine {
  instance: string
  engine_id: string
  stage: string
  status: string
  capacity: number
  active_batch: number
  active_realtime: number
  gpu_memory_used: string
  gpu_memory_total: string
  interfaces: string[]
  loaded_model: string | null
  is_healthy: boolean
}

export interface NodeView {
  node_id: string
  hostname: string
  deploy_env: string
  aws_az: string | null
  aws_instance_type: string | null
  engine_count: number
  engines: NodeEngine[]
  gpu_memory_used_gb: number
  gpu_memory_total_gb: number
  /** M91.7: "booting" = autoscaler shadow node, engines not yet registered */
  state: 'live' | 'booting'
  booting_since: string | null
  shape: string | null
  managed_by: string | null
  boot_timeout_s: number | null
}

// M95: autoscaler visibility
export interface AutoscalerPolicyEcho {
  tasks_per_instance: number | null
  min_instances: number | null
  max_instances: number | null
  scale_down_after_s: number | null
  overrides_applied: string[]
  override_error: string | null
}

export interface AutoscalerBlockedInfo {
  /** M103 'boot_failure': consecutive_ticks carries the boot-failure count */
  kind: 'spot_quota' | 'spot_capacity' | 'boot_failure' | string
  since: string
  consecutive_ticks: number
  detail: string | null
}

/** One autoscaled shape's latest tick snapshot. Decision fields are null
 * when the snapshot is stale, corrupt, or from a newer schema. */
export interface AutoscalerShapeView {
  shape: string
  stale: boolean
  last_tick_at: string | null
  ts: string | null
  action: string | null
  applied: string | null
  desired: number | null
  live: number | null
  pending: number | null
  spot_live: number | null
  on_demand_live: number | null
  max_backlog: number | null
  per_engine: Record<string, { lag: number; in_flight: number }>
  idle_since_s: number | null
  policy: AutoscalerPolicyEcho | null
  blocked: AutoscalerBlockedInfo | null
  earliest_wait_deadline_at: string | null
}

export interface NodesResponse {
  nodes: NodeView[]
  autoscaler: AutoscalerShapeView[]
}

// Webhook types
export interface WebhookEndpoint {
  id: string
  url: string
  events: string[]
  description: string | null
  is_active: boolean
  disabled_reason: string | null
  consecutive_failures: number
  last_success_at: string | null
  created_at: string
  updated_at: string
}

export interface WebhookEndpointCreated extends WebhookEndpoint {
  signing_secret: string
}

export interface WebhookEndpointListResponse {
  endpoints: WebhookEndpoint[]
}

export interface WebhookDelivery {
  id: string
  endpoint_id: string | null
  job_id: string | null
  event_type: string
  status: 'pending' | 'success' | 'failed'
  attempts: number
  last_attempt_at: string | null
  last_status_code: number | null
  last_error: string | null
  created_at: string
}

export interface DeliveryListResponse {
  deliveries: WebhookDelivery[]
  cursor: string | null
  has_more: boolean
}

export interface CreateWebhookRequest {
  url: string
  events: string[]
  description?: string | null
}

export interface UpdateWebhookRequest {
  url?: string
  events?: string[]
  description?: string | null
  is_active?: boolean
}

// Realtime Session types
export type RealtimeSessionStatus = 'active' | 'completed' | 'error' | 'interrupted'

export interface RealtimeSessionSummary {
  id: string
  status: RealtimeSessionStatus
  language: string | null
  model: string | null
  engine_id: string | null
  audio_duration_seconds: number
  segment_count: number
  word_count: number
  retention: number  // 0=transient, -1=permanent, N=days
  started_at: string
  ended_at: string | null
}

export interface RealtimeSessionDetail extends RealtimeSessionSummary {
  encoding: string | null
  sample_rate: number | null
  purge_after?: string
  purged_at?: string
  audio_uri: string | null
  transcript_uri: string | null
  instance: string | null
  client_ip: string | null
  previous_session_id: string | null
  error: string | null
}

export interface RealtimeSessionListResponse {
  sessions: RealtimeSessionSummary[]
  cursor: string | null
  has_more: boolean
}

export interface RealtimeSessionListParams {
  status?: string
  since?: string
  until?: string
  sort?: 'started_desc' | 'started_asc'
  limit?: number
  cursor?: string
}

export interface SessionUtterance {
  id: number
  start: number
  end: number
  text: string
}

export interface SessionTranscript {
  text: string
  utterances?: SessionUtterance[]
}

// Unified segment type for TranscriptViewer component
// Works with both batch Segment and realtime SessionUtterance
export interface UnifiedSegment {
  id: string | number
  start: number
  end: number
  text: string
  redacted_text?: string
  speaker?: string
  confidence?: number
}

// Live transcription types (browser-side real-time session)
export interface LiveTranscriptSegment {
  id: string
  text: string
  start: number
  end: number
  confidence?: number
  words?: Array<{ word: string; start: number; end: number; confidence: number }>
}

export interface LiveSessionConfig {
  language: string
  model: string
  enableVad: boolean
  interimResults: boolean
  vocabulary?: string[]
  deviceId?: string
}

export type LiveSessionState = 'idle' | 'connecting' | 'recording' | 'stopping' | 'completed' | 'error'

// Audit Log types
export type AuditActorType = 'api_key' | 'system' | 'console_user' | 'webhook'

export interface AuditEvent {
  id: number
  timestamp: string
  correlation_id: string | null
  tenant_id: string | null
  actor_type: AuditActorType
  actor_id: string
  action: string
  resource_type: string
  resource_id: string
  detail: Record<string, unknown> | null
  ip_address: string | null
  user_agent: string | null
}

export interface AuditListResponse {
  events: AuditEvent[]
  cursor: string | null
  has_more: boolean
}

// Settings types
export interface SettingValue {
  key: string
  label: string
  description: string
  value_type: 'int' | 'float' | 'bool' | 'string' | 'select'
  value: unknown
  default_value: unknown
  is_overridden: boolean
  env_var: string
  min_value?: number | null
  max_value?: number | null
  options?: string[] | null
  option_labels?: string[] | null
  /** M95: unset (no DB row) means inherit from an external source. */
  nullable?: boolean
  /** What the external consumer reports as in force. */
  effective_value?: unknown
  /** False when the external source can't answer — render "unknown", never a guess. */
  effective_known?: boolean
  /** Set when the external consumer rejected the override. */
  override_error?: string | null
}

export interface NamespaceSettings {
  namespace: string
  label: string
  description: string
  editable: boolean
  settings: SettingValue[]
  updated_at: string | null
  /** M95: external consumer rejected the overrides (banner). */
  override_error?: string | null
  /** Keys saved but not yet picked up by the external consumer. */
  overrides_pending?: string[]
  /** Whether the post-write Redis mirror sync succeeded. */
  redis_synced?: boolean | null
}

export interface NamespaceSummary {
  namespace: string
  label: string
  description: string
  editable: boolean
  setting_count: number
  has_overrides: boolean
}

export interface SettingsNamespaceListResponse {
  namespaces: NamespaceSummary[]
}

export interface UpdateSettingsRequest {
  settings: Record<string, unknown>
  expected_updated_at?: string | null
}

// Metrics types (for dashboard charts)
export interface ThroughputBucket {
  hour: string
  completed: number
  failed: number
}

export interface SuccessRate {
  window: string  // "1h" | "24h"
  total: number
  completed: number
  failed: number
  rate: number  // 0.0 – 1.0
}

export interface EngineMetric {
  engine_id: string
  stage: string
  completed: number
  failed: number
  avg_duration_ms: number | null
  p95_duration_ms: number | null
  queue_depth: number
}

export interface MetricsResponse {
  throughput: ThroughputBucket[]
  success_rates: SuccessRate[]
  total_audio_minutes: number
  total_jobs_all_time: number
  engines: EngineMetric[]
  grafana_url: string | null
}

export interface AuditListParams {
  tenant_id?: string
  action?: string
  resource_type?: string
  resource_id?: string
  actor_id?: string
  since?: string
  until?: string
  sort?: 'timestamp_desc' | 'timestamp_asc'
  limit?: number
  cursor?: string
}

// Job creation types
export type SpeakerDetection = 'none' | 'diarize' | 'per_channel'
export type TimestampsGranularity = 'none' | 'segment' | 'word'
export type PIIRedactionMode = 'silence' | 'beep'

export interface CreateJobRequest {
  // Source (one of these is required)
  file?: File
  audio_url?: string
  // Basic settings
  language?: string
  speaker_detection?: SpeakerDetection
  num_speakers?: number
  min_speakers?: number
  max_speakers?: number
  timestamps_granularity?: TimestampsGranularity
  // Advanced settings
  model?: string
  model_diarize?: string
  vocabulary?: string[]
  retention?: string
  // PII settings
  pii_detection?: boolean
  pii_entity_types?: string[]
  redact_pii_audio?: boolean
  pii_redaction_mode?: PIIRedactionMode
}

export interface CreateJobResponse {
  id: string
  status: JobStatus
  display_name?: string
  created_at: string
}

// Capabilities types (for /v1/engines and /v1/engines/capabilities)
export interface EngineCapabilities {
  supports_word_timestamps: boolean
  supports_native_streaming: boolean
  max_audio_duration_s: number | null
  max_concurrency: number | null
}

export interface Engine {
  id: string
  name: string | null
  stage: string
  version: string
  status: 'running' | 'available' | 'unhealthy'
  capabilities: EngineCapabilities
}

export interface EnginesListResponse {
  engines: Engine[]
  total: number
}

export interface StageCapabilities {
  engines: string[]
  supports_word_timestamps: boolean
  supports_native_streaming: boolean
}

export interface CapabilitiesResponse {
  stages: Record<string, StageCapabilities>
  max_audio_duration_s: number | null
  supported_formats: string[]
}

// Model catalog types (M36)
export interface ModelCapabilities {
  word_timestamps: boolean
  punctuation: boolean
  capitalization: boolean
  native_streaming: boolean
  max_audio_duration_s: number | null
}

export interface ModelHardware {
  min_vram_gb: number | null
  supports_cpu: boolean
  min_ram_gb: number | null
}

export interface ModelPerformance {
  rtf_gpu: number | null
  rtf_cpu: number | null
}

export interface Model {
  id: string
  object: 'model'
  name: string
  engine_id: string
  loaded_model_id: string
  source: string | null
  size_gb: number | null
  stage: string | null
  languages: string[] | null // null means multilingual
  capabilities: ModelCapabilities
  hardware: ModelHardware
  performance: ModelPerformance
}

export interface ModelListResponse {
  object: 'list'
  data: Model[]
}

// Model Registry types (M42)
export type ModelStatus = 'not_downloaded' | 'downloading' | 'ready' | 'failed'

export interface ModelRegistryEntry {
  id: string
  /** Short names the server accepts in place of the id, e.g. "whisper-base". */
  aliases?: string[]
  name: string | null
  engine_id: string
  loaded_model_id: string
  stage: string
  status: ModelStatus
  download_path: string | null
  size_bytes: number | null
  expected_total_bytes: number | null
  downloaded_bytes: number | null
  download_progress?: number
  progress_updated_at: string | null
  downloaded_at: string | null

  // Capabilities
  word_timestamps: boolean
  punctuation: boolean
  capitalization: boolean
  native_streaming: boolean

  // Hardware
  min_vram_gb: number | null
  min_ram_gb: number | null
  supports_cpu: boolean

  // Source metadata
  source: string | null
  library_name: string | null
  languages: string[] | null
  metadata: {
    downloads?: number
    likes?: number
    tags?: string[]
    pipeline_tag?: string
    error?: string
  }

  last_used_at: string | null
  created_at: string
  updated_at: string
}

export interface ModelRegistryListResponse {
  object: 'list'
  data: ModelRegistryEntry[]
}

export interface ModelFilters {
  stage?: string
  engine_id?: string
  status?: ModelStatus
  search?: string
}

export interface HFResolveRequest {
  model_id: string
  auto_register?: boolean
}

export interface HFResolveResponse {
  model_id: string
  can_route: boolean
  resolved_engine_id: string | null
  library_name: string | null
  pipeline_tag: string | null
  languages: string[]
  downloads: number
  likes: number
  error?: string
}

export interface HFMappingsResponse {
  library_to_engine_id: Record<string, string>
  tag_to_engine_id: Record<string, string>
}

export interface PullModelResponse {
  message: string
  model_id: string
}

export interface DeleteModelResponse {
  message: string
}

export interface SyncModelsResponse {
  updated: number
  unchanged: number
}

// Queue Board (M87)

export interface QueueBoardTask {
  task_id: string
  job_id: string
  stage: string // normalized, no _ch0/_ch1 suffix
  status: TaskStatus
  engine_id: string | null
  duration_ms: number | null
  wait_ms: number | null
  started_at: string | null
  completed_at: string | null
  error: string | null
}

export interface QueueBoardJob {
  job_id: string
  display_name: string | null
  status: 'pending' | 'running'
  created_at: string
  audio_duration_seconds: number | null
}

export interface QueueBoardStageHealth {
  stage: string
  queue_depth: number
  processing: number
  total_workers: number
  avg_duration_ms: number | null
}

export interface QueueBoardResponse {
  jobs: QueueBoardJob[]
  tasks: QueueBoardTask[]
  visible_stages: string[]
  hidden_stages: string[]
  stages: QueueBoardStageHealth[]
  completed_last_hour: number
  avg_pipeline_ms: number | null
}
