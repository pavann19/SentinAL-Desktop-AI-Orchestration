import pytest

from agentic_core.router import needs_semantic_review


@pytest.mark.parametrize('intent,prompt,review', [
    ('MediaControlIntent', 'start rain sounds', True),
    ('MediaControlIntent', 'play an ocean recording', True),
    ('MediaControlIntent', 'pause the music', False),
    ('MediaControlIntent', 'turn the volume down', False),
    ('ConversationalIntent', "After work, let's play a podcast", True),
    ('ConversationalIntent', 'could you install that package', True),
    ('ConversationalIntent', 'I enjoy playing piano', False),
    ('ConversationalIntent', 'tell me a joke', False),
])
def test_contradictory_labels_are_reviewed_not_silently_overridden(intent, prompt, review):
    assert needs_semantic_review(intent, prompt) is review


def test_single_project_request_does_not_bypass_classifier(monkeypatch):
    from unittest.mock import MagicMock, patch

    from agentic_core import processor
    router = MagicMock()
    router.route.return_value = {'intent': 'ProjectScaffoldIntent', 'confidence': .95}
    llm = MagicMock()
    llm.invoke.return_value.content = '{"intent":"ProjectScaffoldIntent","framework":"workspace","project_name":"sample"}'
    monkeypatch.setattr(processor, '_get_routing_llm', lambda *_: llm)
    with patch('agentic_core.router.router', router):
        result = processor.extract_intent('can you make a new python project')
    router.route.assert_called_once()
    assert result[0]['intent'] == 'ProjectScaffoldIntent'
    assert result[0]['framework'] == 'workspace'


def test_classifier_definitions_match_declared_capabilities():
    from agentic_core.processor import _routing_guide
    from config.capability_contracts import CONTRACTS
    guide = _routing_guide()
    assert all(contract.intent in guide and contract.summary in guide for contract in CONTRACTS)
    assert 'existing playback' in guide
