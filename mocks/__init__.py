"""Stand-in implementations of A, B and C so the harness runs end to end on
real TravelPlanner tasks before the real modules land. Owners replace them by
changing ``modules:`` in a config file. Not part of any reported result.

Importing this package registers: constraint_manager:oracle,
retriever:fixed_topk, planner:greedy.
"""

from mocks import greedy_planner, oracle_constraints, topk_retriever  # noqa: F401
