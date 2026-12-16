"""Offline tests for the approval rule. No model calls: python -m pytest tests"""
import pytest

from app import is_observation_only

EXEMPT = [
    "Monitor incoming connection counts",
    "Verify search-index query latency",
    "Check orders-db CPU",
    "Watch the checkout-api error rate",
]

NEEDS_A_HUMAN = [
    "Revert deploy d-1039 to restore search cache TTL back to 600s.",
    "Temporarily scale up search-index replica count",
    "Roll back deployment d-1042",
    "Monitor, then scale search-index to zero",
    "Check and drain the queue",
    "Verify by removing the cache entry",
    "Confirm and reboot search-index",
    "Verify search-index by scaling it to zero replicas",
    "Verify database health and connection limits",
    "Fail over payments-gateway",
    "Clear the orders-db connection cache",
]


@pytest.mark.parametrize("action", EXEMPT)
def test_single_observations_are_exempt(action):
    assert is_observation_only(action)


@pytest.mark.parametrize("action", NEEDS_A_HUMAN)
def test_anything_that_changes_or_chains_needs_a_human(action):
    assert not is_observation_only(action)
