"""Asks TabICLv2. Runs with the Python of the models folder and knows nothing of QTrader.

usage: python -I tabicl_helper.py WEIGHTS ASKED ANSWERED
ASKED holds the examples of all rounds (X, y), what is asked (Q) and the number of rounds.
"""

import gc
import sys

import numpy as np
import torch
from tabicl import TabICLRegressor


def ask(weights, device, X, y, Q, seed):
    model = TabICLRegressor(
        n_estimators=1, model_path=weights, allow_auto_download=False, device=device, random_state=seed
    )
    model.fit(X, y)
    said = np.asarray(model.predict(Q), dtype=np.float64)
    del model
    gc.collect()
    return said


def main(weights, asked, answered):
    with np.load(asked, allow_pickle=False) as kept:
        X, y, Q, rounds = kept["X"].astype(np.float32), kept["y"], kept["Q"], int(kept["rounds"])
    device, total = "cuda" if torch.cuda.is_available() else "cpu", np.zeros(len(Q))
    for n, (x, target) in enumerate(zip(np.split(X, rounds), np.split(y, rounds), strict=True)):
        try:
            total += ask(weights, device, x, target, Q, n)
        except torch.cuda.OutOfMemoryError:  # something else is using the graphics card
            device = "cpu"
            torch.cuda.empty_cache()
            total += ask(weights, device, x, target, Q, n)
    np.savez(answered, said=total / rounds)


if __name__ == "__main__":
    main(*sys.argv[1:])
