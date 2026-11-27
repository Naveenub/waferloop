"""timm CNN wafer-map classifier. Drop-in for `wafermap.WaferMapClassifier`.

Same surface: fit(maps, labels), predict_with_confidence(maps), predict(maps). Input encoding is
WM-811K (0 = no die, 1 = pass, 2 = fail), any map size. Each map becomes 3 channels (die, pass,
fail) area-resampled to `img_size`, so die-count differences between products do not matter.

Air-gap friendly: `pretrained=False` always; weights come only from your own training data.
Confidence is the softmax max and is NOT calibrated. Torch is imported lazily (extra `cnn`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np


def _torch() -> Any:
    try:
        import torch
    except ImportError as e:  # pragma: no cover
        raise ImportError("CnnWaferMapClassifier needs the `cnn` extra: torch and timm") from e
    return torch


def encode(wm: np.ndarray, img_size: int = 64) -> np.ndarray:
    """(H, W) WM-811K map -> (3, img_size, img_size) float32. Rejects empty or malformed maps."""
    wm = np.asarray(wm)
    if wm.ndim != 2:
        raise ValueError("wafer map must be 2-D")
    if wm.size and (wm.min() < 0 or wm.max() > 2):
        raise ValueError("wafer map values must be 0, 1 or 2")
    if not (wm > 0).any():
        raise ValueError("wafer map has no die")
    torch = _torch()
    x = torch.from_numpy(np.stack([wm > 0, wm == 1, wm == 2]).astype(np.float32))[None]
    return torch.nn.functional.interpolate(x, size=(img_size, img_size), mode="area")[0].numpy()


class CnnWaferMapClassifier:
    def __init__(
        self,
        seed: int = 0,
        arch: str = "resnet10t",
        img_size: int = 64,
        epochs: int = 30,
        batch_size: int = 32,
        lr: float = 2e-3,
        device: str = "cpu",
    ):
        self.seed, self.arch, self.img_size = seed, arch, img_size
        self.epochs, self.batch_size, self.lr, self.device = epochs, batch_size, lr, device
        self.classes_: list[str] = []
        self.net: Any = None

    def _build(self, n_classes: int) -> Any:
        import timm  # type: ignore[import-not-found]

        return timm.create_model(self.arch, pretrained=False, in_chans=3, num_classes=n_classes)

    def fit(self, maps: list[np.ndarray], labels: list[str]) -> CnnWaferMapClassifier:
        if len(maps) != len(labels) or not maps:
            raise ValueError("maps and labels must be non-empty and the same length")
        torch = _torch()
        torch.manual_seed(self.seed)
        torch.set_num_threads(1)  # deterministic on CPU
        self.classes_ = sorted(set(labels))
        idx = {c: i for i, c in enumerate(self.classes_)}
        x = torch.from_numpy(np.stack([encode(m, self.img_size) for m in maps]))
        y = torch.tensor([idx[lab] for lab in labels])
        counts = torch.bincount(y, minlength=len(self.classes_)).float()
        weight = (counts.sum() / (len(counts) * counts.clamp(min=1))).to(self.device)
        self.net = self._build(len(self.classes_)).to(self.device)
        opt = torch.optim.AdamW(self.net.parameters(), lr=self.lr, weight_decay=1e-2)
        steps = self.epochs * -(-len(x) // self.batch_size)
        sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=self.lr, total_steps=steps)
        loss_fn = torch.nn.CrossEntropyLoss(weight=weight)
        gen = torch.Generator().manual_seed(self.seed)
        self.net.train()
        for _ in range(self.epochs):
            perm = torch.randperm(len(x), generator=gen)
            for s in range(0, len(x), self.batch_size):
                b = perm[s : s + self.batch_size]
                xb = self._augment(x[b], gen).to(self.device)
                opt.zero_grad()
                loss_fn(self.net(xb), y[b].to(self.device)).backward()
                opt.step()
                sched.step()
        self.net.eval()
        return self

    @staticmethod
    def _augment(xb: Any, gen: Any) -> Any:
        """Random D4 symmetry per batch. Defect classes are rotation/flip invariant."""
        torch = _torch()
        k = int(torch.randint(0, 4, (1,), generator=gen))
        xb = torch.rot90(xb, k, dims=(2, 3))
        if int(torch.randint(0, 2, (1,), generator=gen)):
            xb = torch.flip(xb, dims=(3,))
        return xb

    def predict_with_confidence(self, maps: list[np.ndarray]) -> list[tuple[str, float]]:
        if self.net is None:
            raise RuntimeError("model is not fitted or loaded")
        torch = _torch()
        x = torch.from_numpy(np.stack([encode(m, self.img_size) for m in maps])).to(self.device)
        with torch.no_grad():
            proba = torch.softmax(self.net(x), dim=1).cpu().numpy()
        idx = proba.argmax(axis=1)
        return [(self.classes_[i], float(p[i])) for i, p in zip(idx, proba, strict=True)]

    def predict(self, maps: list[np.ndarray]) -> list[str]:
        return [lab for lab, _ in self.predict_with_confidence(maps)]

    def save(self, path: str | Path) -> None:
        if self.net is None:
            raise RuntimeError("nothing to save")
        _torch().save(
            {
                "arch": self.arch,
                "img_size": self.img_size,
                "classes": self.classes_,
                "state": self.net.state_dict(),
            },
            str(path),
        )

    @classmethod
    def load(cls, path: str | Path, device: str = "cpu") -> CnnWaferMapClassifier:
        # weights_only=True: the file can hold tensors and plain types, never arbitrary pickles
        blob = _torch().load(str(path), map_location=device, weights_only=True)
        m = cls(arch=blob["arch"], img_size=blob["img_size"], device=device)
        m.classes_ = list(blob["classes"])
        m.net = m._build(len(m.classes_)).to(device)
        m.net.load_state_dict(blob["state"])
        m.net.eval()
        return m
