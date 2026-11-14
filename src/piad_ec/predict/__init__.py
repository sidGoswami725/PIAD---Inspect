"""Phase 3A: model-agnostic prediction pipeline.

Models see only image paths grouped into fit / val / test (``data.CategorySplit``); labels and masks are
never passed to them. Predictions are written in the format of docs/EVALUATION_PROTOCOL.md §8
(``writer.PredictionWriter``) and checked independently before evaluation (``validate``).
"""
