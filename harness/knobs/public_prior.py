"""Knobs of public prior (#2287)."""
from harness.knobs.base import _k

KNOBS = [
    _k("public_prior_min_losses", ["harness/public_prior.py:MIN_LOSSES"], [3, 5, 8, 12],
       note="stored paired losses near a candidate's size, with no win, before size refuses (#2287)"),
    _k("public_prior_score_margin", ["harness/public_prior.py:SCORE_MARGIN"], [4, 6, 8, 10, 12], unit="points",
       note="points of a published coding score a candidate may trail the incumbent by and still be fetched (#2287)"),
    _k("public_prior_size_ceiling", ["harness/public_prior.py:SIZE_CEILING"], [0.25, 0.35, 0.5, 0.7],
       note="share of the incumbent's parameters at or above which size never refuses (#2287)"),
]
