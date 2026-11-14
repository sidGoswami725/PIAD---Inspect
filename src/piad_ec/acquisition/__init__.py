"""Image acquisition (Phase 6.3): replaceable image sources, a bounded frame queue and the acquisition-session manager.

All sources hand frames to the same pipeline (``AcquisitionManager`` -> inspection workers -> the existing decision
coordinator through the application's submission service). Nothing here knows about models, routing or HTTP.

  frames.py    CapturedFrame (encoded bytes + capture metadata), FrameFailure, image validation
  queue.py     FrameQueue: bounded; policy 'block' (folder: backpressure, nothing dropped) or 'drop_oldest' /
               'drop_newest' (cameras: frames dropped and counted)
  folder.py    allowed folder roots (no path traversal), deterministic listing, FolderSource (pull)
  camera.py    DeviceCameraSource (pull) over a replaceable capture backend (OpenCV / V4L2 by default)
  browser.py   BrowserCameraSource (push: frames posted by the browser to the ingest endpoint)
  manager.py   AcquisitionManager: one active session, lifecycle, acquisition thread, inspection workers, counters
"""
