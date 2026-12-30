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
