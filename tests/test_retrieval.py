import math

import pytest

from economy_flow_rag.retrieval import reciprocal_rank_fusion, vector_literal


def test_rrf_rewards_agreement_without_adding_incompatible_scores() -> None:
    ranking = reciprocal_rank_fusion([["a", "shared"], ["b", "shared"]])
    assert ranking[0][0] == "shared"
    assert ranking[0][1] == pytest.approx(2 / 62)


def test_vectors_reject_wrong_dimensions_nonfinite_and_zero() -> None:
    for vector in ([1.0], [0.0] * 768, [math.nan] + [1.0] * 767):
        with pytest.raises(ValueError):
            vector_literal(vector)
    assert vector_literal([1.0] + [0.0] * 767).startswith("[1.0,0.0")
