from scripts.voice_field_eval import summarize, word_errors


def test_word_errors_include_insertions_deletions_and_missed_wakes():
    assert word_errors('open Chrome', 'Open Chrome!') == (0, 2)
    assert word_errors('open Chrome', '') == (2, 2)
    assert word_errors('open Chrome', 'please open Chrome') == (1, 2)
    assert word_errors('open Chrome', 'open home') == (1, 2)


def test_report_does_not_discard_missed_trials():
    result = summarize([{'reference': 'open Chrome', 'recognized': 'open Chrome', 'latency_ms': 100},
                        {'reference': 'hello', 'recognized': None}])
    assert result['trials'] == 2
    assert result['misses'] == 1
    assert result['word_error_rate'] == 1 / 3
    assert result['response_median_ms'] == 100
