"""Independent random streams per generator module.

Each module draws from its own stream spawned from the master seed, so adding a random draw in one module does
not shift the data of the others.
"""

from __future__ import annotations

import numpy as np

from src.generator.config import Config

# Order is part of the reproducibility contract: append new names, never reorder.
STREAMS = ("workforce", "compensation", "attendance", "absence", "budget", "defects")


def stream(cfg: Config, name: str) -> np.random.Generator:
    children = np.random.SeedSequence(cfg.seed).spawn(len(STREAMS))
    return np.random.default_rng(children[STREAMS.index(name)])
