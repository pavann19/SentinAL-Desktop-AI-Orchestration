import base64
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from interfaces.voice import recognition as rec


@pytest.mark.parametrize('consent,enabled', [(False, 'true'), (True, 'false'), ('true', 'true')])
def test_google_refuses_without_exact_consent_and_enable(monkeypatch, consent, enabled):
    monkeypatch.setenv('SENTINAL_GOOGLE_STT_ENABLED', enabled)
    with patch.object(rec.httpx, 'post') as post, patch.object(rec, '_google_headers') as credentials:
        with pytest.raises(PermissionError):
            rec.recognize_google(b'\0\0' * 16000, consent=consent)
        post.assert_not_called()
        credentials.assert_not_called()


@pytest.mark.parametrize('pcm,rate', [(b'', 16000), (b'1', 16000), (b'12', True),
                                     (b'12', 1234), (b'\0\0' * 16000 * 16, 16000)],
                         ids=['empty', 'odd-bytes', 'boolean-rate', 'unsupported-rate', 'too-long'])
def test_invalid_audio_rejected(pcm, rate):
    with pytest.raises(ValueError):
        rec.validate_pcm(pcm, rate)


@pytest.mark.parametrize('model', ['command_and_search', 'chirp_3'])
def test_google_fixed_endpoint_no_redirect_or_retry(monkeypatch, model):
    monkeypatch.setenv('SENTINAL_GOOGLE_STT_ENABLED', 'true')
    monkeypatch.setenv('SENTINAL_GOOGLE_PROJECT', 'example-project')
    monkeypatch.setenv('SENTINAL_GOOGLE_STT_MODEL', model)
    response = MagicMock(status_code=200)
    response.json.return_value = {'results': [{'alternatives': [{'transcript': 'open Chrome', 'confidence': .9}]}]}
    with patch.object(rec, '_google_headers', return_value={'Authorization': 'Bearer test'}), patch.object(
        rec.httpx, 'post', return_value=response
    ) as post:
        result = rec.recognize_google(b'\0\0' * 16000, consent=True)
    assert result['text'] == 'open Chrome'
    assert result['model'] == model
    assert post.call_count == 1
    assert post.call_args.args[0].startswith('https://eu-speech.googleapis.com/')
    assert post.call_args.kwargs['follow_redirects'] is False


def test_local_consumes_generator_and_rejects_silence_hallucination():
    model = MagicMock()
    model.transcribe.return_value = (iter([
        SimpleNamespace(text=' Open Chrome ', avg_logprob=-.2, no_speech_prob=.1),
        SimpleNamespace(text='invented phrase', avg_logprob=-.1, no_speech_prob=.9),
        SimpleNamespace(text='unclear', avg_logprob=-2, no_speech_prob=.1),
    ]), None)
    with patch.object(rec, 'local_model', return_value=model), patch.object(rec.httpx, 'post') as post:
        result = rec.recognize_local(b'\0\0' * 16000)
    assert result['text'] == 'Open Chrome'
    assert result['cloud_upload'] is False
    post.assert_not_called()
    assert model.transcribe.call_args.kwargs['condition_on_previous_text'] is False


def test_default_listener_never_initializes_cloud(monkeypatch):
    from interfaces.voice.stt_service import STTService
    monkeypatch.delenv('STT_PROVIDER', raising=False)
    monkeypatch.setenv('DEEPGRAM_API_KEY', 'present-but-not-consent')
    with patch('interfaces.voice.stt_service.ws_connect') as connection:
        service = STTService()
    assert service._provider == 'local'
    assert service._audio_q.maxsize == 256
    connection.assert_not_called()


@pytest.mark.asyncio
async def test_manual_recording_cannot_execute_twice():
    import time

    from interfaces.voice.stt_service import STTService
    service = object.__new__(STTService)
    service._manual_until = time.monotonic() + 30
    service._callback = MagicMock()
    await service._process_transcript('Hey Jarvis open Chrome')
    service._callback.assert_not_called()


def test_uncached_local_model_does_not_download_during_capture(monkeypatch):
    monkeypatch.setattr(rec, '_local_model', None)
    with patch('faster_whisper.utils.download_model', side_effect=OSError('uncached')) as download, \
         pytest.raises(RuntimeError, match='prepare_voice_model'):
        rec.recognize_local(b'\0\0' * 16000)
    assert download.call_args.kwargs['local_files_only'] is True


def test_websocket_recognition_is_preview_only_and_consent_checked(monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi.testclient import TestClient

    import main
    monkeypatch.setattr(main.task_manager, 'submit_task', AsyncMock())
    monkeypatch.setattr(main.task_manager, 'cancel_tasks_for_websocket', AsyncMock())
    with patch.object(rec, 'recognize_local', return_value={'provider': 'local', 'text': 'delete report.txt'}), patch.object(
        rec, 'recognize_google', wraps=rec.recognize_google
    ) as cloud:
        client = TestClient(main.app)
        with client.websocket_connect('/ws/agent') as socket:
            socket.send_json({'type': 'authenticate', 'token': main.API_TOKEN})
            assert socket.receive_json()['type'] == 'authenticated'
            message = {'type': 'voice_transcribe', 'audio': base64.b64encode(b'\0\0' * 16000).decode(),
                       'sample_rate': 16000, 'request_id': 'test-local'}
            socket.send_json(message)
            preview = socket.receive_json()
            assert preview['type'] == 'voice_transcript'
            assert preview['text'] == 'delete report.txt'
            assert preview['request_id'] == 'test-local'
            main.task_manager.submit_task.assert_not_called()
            socket.send_json({**message, 'provider': 'google', 'consent': False})
            assert socket.receive_json()['error']
            cloud.assert_called_once()
            main.task_manager.submit_task.assert_not_called()
            socket.send_json({**message, 'audio': 'malformed!'})
            assert socket.receive_json()['error']
        client.close()


@pytest.mark.parametrize('endpoint', ['/ws/agent', '/ws/telemetry'])
@pytest.mark.parametrize('origin', ['https://example.com', 'null', 'http://127.0.0.1:5173.evil.example'])
def test_foreign_websites_cannot_use_local_voice_or_read_telemetry(endpoint, origin):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    import main
    client = TestClient(main.app)
    with pytest.raises(WebSocketDisconnect) as closed, client.websocket_connect(endpoint, headers={'Origin': origin}):
        pass
    assert closed.value.code == 1008
    client.close()
