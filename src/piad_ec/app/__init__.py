"""Phase 6 inspection application backend (FastAPI + Uvicorn) on top of ``piad_ec.service``.

Modules: ``config`` (YAML + environment), ``logs`` (JSON-lines logging), ``storage`` (images / thumbnails /
heatmaps as files), ``remote`` (HTTP boundary to inference services), ``routing`` (policies from stored evidence),
``context`` (start-up assembly), ``services`` (framework-free application logic), ``explain`` (routing explanation,
timeline), ``api`` (HTTP routes). Run: ``python -m piad_ec.app --config configs/app/default.yaml``.
"""
