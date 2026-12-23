"""Entry point for the venv executor's child process.

Run as ``python -m dalston.engine_sdk.executors``. Running the
``venv_executor`` module directly with ``-m`` makes runpy warn, because the
package ``__init__`` has already imported it.
"""

from dalston.engine_sdk.executors.venv_executor import main

raise SystemExit(main())
