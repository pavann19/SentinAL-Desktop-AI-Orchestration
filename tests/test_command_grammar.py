import pytest

from agentic_core.command_grammar import explicit_intent


@pytest.mark.parametrize('prompt,expected', [
    ('Please open Chrome', 'ApplicationLaunchIntent'),
    ('Visit the weather site', 'WebNavigationIntent'),
    ('Look up distributed consensus', 'InformationRetrievalIntent'),
    ('Remind me to call the dentist tomorrow', 'SchedulerIntent'),
    ('Pause the music', 'MediaControlIntent'),
    ('Show the running processes', 'ProcessManagementIntent'),
    ('open https://example.com', 'WebNavigationIntent'),
])
def test_explicit_single_commands(prompt, expected):
    assert explicit_intent(prompt) == expected


@pytest.mark.parametrize('prompt', [
    "Don't open Chrome", 'open chrome then delete a file', 'open chrome and launch notepad',
    'Why would someone pause the music?', 'I said "open Chrome"',
    'open chrome; delete a file', 'open chrome\nlaunch notepad', 'please do not pause',
    'open arbitrary executable', 'search',
])
def test_grammar_abstains_on_ambiguous_or_multiple_actions(prompt):
    assert explicit_intent(prompt) is None


@pytest.mark.parametrize('prompt', [
    'my screen is a mess, please open Chrome',
    'Before I forget, delete the leftover configs',
    'search for pizza and calorie info',
])
def test_splitter_does_not_turn_context_into_actions(prompt):
    from agentic_core.processor import split_multistep
    assert split_multistep(prompt) == [prompt]


def test_splitter_preserves_target_case():
    from agentic_core.processor import split_multistep
    assert split_multistep('open Chrome and close Notepad') == ['open Chrome', 'close Notepad']


def test_supported_single_scaffold_uses_native_capability():
    from agentic_core.capability_manifest import validate_plan
    from agentic_core.processor import deterministic_fast_path
    plan = deterministic_fast_path('PLEASE BUILD A FLASK API')
    assert plan[0]['intent'] == 'ProjectScaffoldIntent'
    assert plan[0]['framework'] == 'flask'
    assert validate_plan(plan)[0] is True
    assert deterministic_fast_path('build a flask api and then deploy it') is None
