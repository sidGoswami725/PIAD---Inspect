"""Build a category's ``RoutingPolicy`` from configuration, with every threshold traced to stored evidence.

Threshold specifications (exactly one key each):
    {value: x}                    a literal number (must be justified in the config comment)
    {edge_val_quantile: q}        quantile q of the edge model's stored VALIDATION-normal scores (predict run of its
                                  registry entry; label-free)
    {edge_tau: frr_0.05}          validation-derived threshold of the edge model from its 04_evaluate run
    {cloud_tau: frr_0.05}         validation-derived threshold of the cloud model from its 04_evaluate run
No test score or test label is read here. The resulting thresholds and their provenance are recorded with every
decision (``thresholds``) and reported by the models endpoint.
"""
from __future__ import annotations

import csv
import json

import numpy as np

from piad_ec import evaluation_results, prediction_file
from piad_ec.app.config import CategoryConfig, ConfigError
from piad_ec.service.policy import RoutingPolicy


def _eval_tau(eval_run: str, category_key: str, key: str) -> float:
    r = json.loads(evaluation_results(eval_run).read_text())
    try:
        return float(r["categories"][category_key]["image"]["at_threshold"][key]["tau"])
    except KeyError as e:
        raise ConfigError(f"{eval_run}: no threshold {key} for {category_key}") from e


def _val_scores(predict_run: str, category_key: str) -> np.ndarray:
    with open(prediction_file(predict_run), newline="") as fh:
        v = [float(r["score"]) for r in csv.DictReader(fh) if r["category_key"] == category_key and r["split"] == "val"]
    if not v:
        raise ConfigError(f"{predict_run}: no validation scores for {category_key}")
    return np.asarray(v)


def resolve_threshold(spec: dict, cat: CategoryConfig, registry: dict) -> tuple[float, str]:
    if not isinstance(spec, dict) or len(spec) != 1:
        raise ConfigError(f"{cat.category_key}: threshold spec must have exactly one key: {spec}")
    (kind, arg), = spec.items()
    if kind == "value":
        return float(arg), f"value {arg}"
    if kind == "edge_val_quantile":
        run = registry["models"][cat.edge_model]["predict_run"]
        return float(np.quantile(_val_scores(run, cat.category_key), float(arg))), \
            f"quantile {arg} of edge validation scores ({run})"
    if kind == "edge_tau":
        return _eval_tau(cat.edge_eval_run, cat.category_key, arg), f"edge {arg} tau ({cat.edge_eval_run})"
    if kind == "cloud_tau":
        return _eval_tau(cat.cloud_eval_run, cat.category_key, arg), f"cloud {arg} tau ({cat.cloud_eval_run})"
    raise ConfigError(f"{cat.category_key}: unknown threshold spec {kind}")


def build_policy(cat: CategoryConfig, registry: dict) -> tuple[RoutingPolicy, dict]:
    """(policy, provenance of each threshold)."""
    r = dict(cat.routing)
    need = (("policy_id", "status", "cloud_tau") if cat.cloud_only
            else ("policy_id", "status", "normal_at_or_below", "anomaly_above", "cloud_tau"))
    for k in need:
        if k not in r:
            raise ConfigError(f"{cat.category_key}.routing: missing {k}")
    if cat.cloud_only and (r.get("normal_at_or_below") is not None or r.get("anomaly_above") is not None):
        raise ConfigError(f"{cat.category_key}.routing: a PatchCore-only category has no edge thresholds")
    for m in (cat.edge_model, cat.cloud_model):
        if m is not None and m not in registry["models"]:
            raise ConfigError(f"{cat.category_key}: {m} is not a registered model")
    prov, vals = {}, {}
    for k in ("normal_at_or_below", "anomaly_above", "cloud_tau", "fallback_tau"):
        if k in r and r[k] is not None:
            vals[k], prov[k] = resolve_threshold(r[k], cat, registry)
    if cat.cloud_only:
        vals.update(normal_at_or_below=None, anomaly_above=None)
    tsid = (f"{r['policy_id']}:{cat.cloud_eval_run}" if cat.cloud_only
            else f"{r['policy_id']}:{cat.edge_eval_run}+{cat.cloud_eval_run}")
    pol = RoutingPolicy(policy_id=r["policy_id"], status=r["status"], threshold_set_id=tsid,
                        on_system_failure=r.get("on_system_failure", "review"),
                        on_uncertain_without_cloud=r.get("on_uncertain_without_cloud", "review"), **vals)
    return pol, prov
