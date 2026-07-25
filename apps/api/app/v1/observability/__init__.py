"""Phase 6 WS3: observability -- metrics, process guards, and (later) tracing.

The separate worker process launched via `apps/api/start_worker.py` runs
outside this FastAPI process and is therefore NOT represented in any
Prometheus counter exposed by the API's `/metrics` endpoint (added in a
later WS3 task). Any dashboard or alert built on those counters covers only
the API process; worker-side activity needs its own instrumentation before
it can be observed the same way.
"""
