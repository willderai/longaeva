"""The one token estimator. Every cap and budget in this repo counts with est_tokens().

Calibration: 0.374 tokens per UTF-8 byte, measured once on a set of instruction files
(25,230 tokens over 67.5 KB; the measurement files are not part of this repo). The old estimate was
chars/4 = 0.25 per byte, which undercounted by about 1.5x. Re-calibrate here only, with a new
measured figure and its source; nothing else in the repo may hold a tokens-per-byte number.
"""
import math

TOKENS_PER_BYTE = 0.374


def est_tokens(text):
    """Estimated tokens of a string: UTF-8 bytes x 0.374, rounded up. Empty text is 0."""
    return math.ceil(len(text.encode("utf-8", "replace")) * TOKENS_PER_BYTE)
