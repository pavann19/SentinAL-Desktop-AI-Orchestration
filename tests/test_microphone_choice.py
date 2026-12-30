"""The microphone Windows uses is chosen over a louder driver-level duplicate."""
from types import SimpleNamespace

from interfaces.voice import stt_service

_APIS = [{'name': 'MME'}, {'name': 'Windows WASAPI'}, {'name': 'Windows WDM-KS'}]


def _choose(monkeypatch, devices, levels, preferred='Headset X', default=0):
    listed = [{'name': name, 'hostapi': api, 'max_input_channels': 1, 'default_samplerate': 16000}
              for name, api in devices]
    monkeypatch.setattr(stt_service, 'sd', SimpleNamespace(
        query_devices=lambda: listed, query_hostapis=lambda: _APIS,
        default=SimpleNamespace(device=(default, 0))))
    monkeypatch.setenv('SENTINAL_INPUT_DEVICE', preferred)
    selector = stt_service.DeviceSelector()
    monkeypatch.setattr(selector, '_probe_rms', lambda idx, sr: levels[idx])
    return selector.pick_best()['idx']


def test_windows_default_beats_a_louder_direct_driver_entry(monkeypatch):
    devices = [('Headset X', 0), ('Headset X', 1), ('Headset X', 2)]
    assert _choose(monkeypatch, devices, {0: 17.0, 1: 2.0, 2: 25.0}) == 0


def test_a_silent_default_falls_back_to_a_live_duplicate(monkeypatch):
    devices = [('Headset X', 0), ('Headset X', 1), ('Headset X', 2)]
    assert _choose(monkeypatch, devices, {0: 0.0, 1: 9.0, 2: 25.0}) == 1


def test_a_direct_driver_entry_is_used_when_it_is_all_there_is(monkeypatch):
    assert _choose(monkeypatch, [('Headset X', 2)], {0: 25.0}) == 0
