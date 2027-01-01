from agentic_core.capability_manifest import CONTRACT_MAP, validate_plan


def test_all_declared_examples_have_dispatchable_parameter_shapes():
    for intent, contract in CONTRACT_MAP.items():
        for example in contract.examples:
            assert validate_plan([{'intent': intent, **example['params']}]) == (True, '')


def test_entire_plan_is_checked_before_any_dispatch():
    ok, reason = validate_plan([{'intent': 'ApplicationLaunchIntent', 'target': 'notepad'},
                                {'intent': 'GeneralizedOSIntent', 'actions': 'not a list'}])
    assert not ok
    assert 'step 2' in reason


def test_missing_contract_and_non_object_are_rejected():
    assert not validate_plan([{'intent': 'NoSuchIntent'}])[0]
    assert not validate_plan([None])[0]


PROMPT_FALLBACK_INTENTS = ('MediaControlIntent', 'WindowManagementIntent', 'SysUtilityIntent',
                           'DataModelingIntent', 'AcademicResearchIntent', 'DictationIntent')


def test_empty_target_is_accepted_when_the_handler_can_read_the_prompt():
    # The router emits exactly this shape for "mute the volume" or "take a screenshot".
    for intent in PROMPT_FALLBACK_INTENTS:
        assert validate_plan([{'intent': intent, 'target': '', 'prompt': 'mute the volume'}]) == (True, '')
        assert not validate_plan([{'intent': intent, 'target': '', 'prompt': ''}])[0]
        assert not validate_plan([{'intent': intent}])[0]


def test_prompt_does_not_replace_a_target_the_handler_needs():
    for intent in ('ApplicationLaunchIntent', 'WebNavigationIntent', 'FileDeletionIntent'):
        ok, reason = validate_plan([{'intent': intent, 'target': '', 'prompt': 'do it'}])
        assert not ok and "'target'" in reason
