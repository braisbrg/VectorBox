"""A cluster name cut by the token limit is not a name.

2026-12-22: gpt-oss-20b spent the 120-token limit on reasoning, and a cluster was saved as "Wh".
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.clustering_service import ClusteringService


def _reply(text, finish_reason):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=finish_reason)])


@pytest.mark.asyncio
async def test_a_cut_label_moves_on_to_the_next_model(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")  # the model chain is empty without one
    groq = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=AsyncMock(side_effect=[_reply("Wh", "length"), _reply("Whimsical Animated Fantasy", "stop")]))))
    label = await ClusteringService.generate_cluster_label([{"title": "Up", "year": 2009}], ["Animation"], groq)
    assert label == "Whimsical Animated Fantasy"
