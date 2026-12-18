"""Fault detection and classification: PCA T2 / Q monitoring with per-variable contributions.

Train on known-good wafers only. Limits are empirical quantiles of the training scores.

Besides T2 and Q there is a robust exceedance score: the fraction of variables whose robust z (median / MAD of the good 
wafers) is beyond `exceed_z`. PCA T2/Q are dominated by the few high-variance, drifting sensors; on SECOM (590 sensors, 
chronological split) the exceedance score separates fails better than either (docs/phase-3-checklist.md). It is reported 
and gated but is not part of `alarm`.

`max_components` caps the PCA before `var_explained` is applied; `capped_` is True when the cap bound (the variance target 
was not reached), in which case `var_explained` had no effect.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.decomposition import PCA


@dataclass
class FdcScores:
    t2: np.ndarray
    q: np.ndarray
    t2_limit: float
    q_limit: float
    exceed: np.ndarray | None = None
    exceed_limit: float = float("nan")

    @property
    def alarm(self) -> np.ndarray:
        return (self.t2 > self.t2_limit) | (self.q > self.q_limit)


class FdcModel:
    def __init__(
        self,
        var_explained: float = 0.9,
        max_components: int = 20,
        max_missing: float = 0.5,
        quantile: float = 0.995,
        exceed_z: float = 3.5,
    ):
        self.var_explained = var_explained
        self.max_components = max_components
        self.max_missing = max_missing
        self.quantile = quantile
        self.exceed_z = exceed_z

    def fit(self, x: pd.DataFrame) -> "FdcModel":
        keep = x.columns[x.isna().mean() <= self.max_missing]
        x = x[keep]
        keep = x.columns[x.std(skipna=True) > 0]
        x = x[keep]
        if x.shape[0] < 10 or x.shape[1] < 2:
            raise ValueError("need >= 10 good wafers and >= 2 usable variables")
        self.columns_ = list(keep)
        self.median_ = x.median()
        mad = (x - self.median_).abs().median() * 1.4826
        self.scale_ = mad.where(mad > 0, x.std(skipna=True))  # std > 0 here: constants were dropped
        z = self._z(x, fit=True)
        n_comp = min(self.max_components, z.shape[0] - 1, z.shape[1])
        full = PCA(n_components=n_comp, svd_solver="full").fit(z)
        cum = np.cumsum(full.explained_variance_ratio_)
        k = int(np.searchsorted(cum, self.var_explained) + 1)
        self.capped_ = bool(cum[-1] < self.var_explained)
        self.pca_ = PCA(n_components=min(k, n_comp), svd_solver="full").fit(z)
        s = self._score_z(z)
        self.t2_limit_ = float(np.quantile(s[0], self.quantile))
        self.q_limit_ = float(np.quantile(s[1], self.quantile))
        self.exceed_limit_ = float(np.quantile(self._exceed(x), self.quantile))
        return self

    def _exceed(self, x: pd.DataFrame) -> np.ndarray:
        """Fraction of variables beyond exceed_z robust sigmas (missing values count as in-control)."""
        x = x.reindex(columns=self.columns_).fillna(self.median_)
        return ((x - self.median_) / self.scale_).abs().gt(self.exceed_z).mean(axis=1).to_numpy()
       
    def _z(self, x: pd.DataFrame, fit: bool = False) -> np.ndarray:
        x = x.reindex(columns=self.columns_).fillna(self.median_)
        if fit:
            self.mean_ = x.mean()
            self.std_ = x.std().replace(0, 1.0)
        return ((x - self.mean_) / self.std_).to_numpy()

    def _score_z(self, z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        t = self.pca_.transform(z)
        t2 = np.sum(t**2 / self.pca_.explained_variance_, axis=1)
        resid = z - self.pca_.inverse_transform(t)
        return t2, np.sum(resid**2, axis=1)

    def score(self, x: pd.DataFrame) -> FdcScores:
        t2, q = self._score_z(self._z(x))
        return FdcScores(
            t2, q, self.t2_limit_, self.q_limit_, self._exceed(x), self.exceed_limit_
        )

    def contributions(self, x: pd.DataFrame, row: int, top: int = 5) -> list[tuple[str, float]]:
        """Ranked (variable, share) for one wafer: residual (Q) + score-space (T2) parts."""
        z = self._z(x.iloc[[row]])
        t = self.pca_.transform(z)
        p = self.pca_.components_  # (k, m)
        t2_part = np.maximum(((t / self.pca_.explained_variance_) @ p) * z, 0)[0]
        q_part = ((z - self.pca_.inverse_transform(t)) ** 2)[0]
        c = t2_part / max(t2_part.sum(), 1e-12) + q_part / max(q_part.sum(), 1e-12)
        order = np.argsort(c)[::-1][:top]
        total = c.sum()
        return [(self.columns_[i], float(c[i] / total)) for i in order]
