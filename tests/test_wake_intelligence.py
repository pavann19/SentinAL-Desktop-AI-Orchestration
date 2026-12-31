"""Tests for the actual transcript wake engine; no hardware or silent skips."""
import pytest
from interfaces.voice.wake_intelligence import WakeIntelligenceEngine

@pytest.mark.parametrize('text', ['Jarvis', 'Hey Jarvis', 'Hey, Jarvis!', 'okay jarves'])
def test_wake_variants(text):
    assert WakeIntelligenceEngine().process(text).is_wake

@pytest.mark.parametrize('text', ['', 'harvest time', 'java service', 'Hey Jack', 'Hey Janice', 'What is the time now?', 'open chrome'])
def test_non_wake_speech_is_rejected(text):
    assert not WakeIntelligenceEngine().process(text).is_wake

def test_stop_is_interrupt():
    assert WakeIntelligenceEngine().process('stop').is_interrupt

def test_embedded_command():
    result = WakeIntelligenceEngine().process('Hey Jarvis, open Chrome')
    assert result.is_wake and result.is_embedded
    assert result.clean_command == 'open Chrome'

def test_hardware_wake_keeps_payload():
    result = WakeIntelligenceEngine().process("Jarvis, what's the time?", hardware_fired=True)
    assert result.is_wake
    assert result.clean_command == "what's the time?"
