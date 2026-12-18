from __future__ import annotations

import pytest

from yt_dlp.extractor.youtube._streaming.sabr.part import FormatInitializedSabrPart
from yt_dlp.extractor.youtube._streaming.sabr.stream import DEFAULT_DEEP_REWIND_MAX_STALLED_REQUESTS, DeepRewindState
from test.test_sabr.test_stream.helpers import (
    VALID_LIVE_URL,
    handle_media_init_part,
    mock_time,
    setup_sabr_stream_av,
)
from test.test_sabr.test_stream.test_deep_rewind import (
    SEGMENT_TARGET_DURATION_MS,
    DeepRewindLiveAVProfile,
    FallBehindLiveAVProfile,
    info_messages,
    received_segments,
    warning_messages,
)

TOTAL_SEGMENTS = 30
# With 6 DVR segments, segment 7 is the broadcast head when the download starts
START_HEAD = 7


def download(logger, client_info, broadcast_extra_duration_ms, profile_class=DeepRewindLiveAVProfile,
             restore_start_head=None, enable_broadcast_deep_rewind=False, **options):
    """Download a live broadcast from the start (--live-from-start)"""
    profile = profile_class({
        'total_segments': TOTAL_SEGMENTS,
        'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
        'dvr_segments': 6,
        **options,
    })
    sabr_stream, rh, (audio_selector, video_selector) = setup_sabr_stream_av(
        sabr_response_processor=profile,
        client_info=client_info,
        logger=logger,
        url=VALID_LIVE_URL,
        broadcast_segment_target_duration_sec=SEGMENT_TARGET_DURATION_MS // 1000,
        start_time_ms=0,
        enable_broadcast_deep_rewind=enable_broadcast_deep_rewind,
        broadcast_extra_duration_ms=broadcast_extra_duration_ms,
    )
    parts = []
    for part in sabr_stream:
        if restore_start_head is not None and isinstance(part, FormatInitializedSabrPart):
            sabr_stream.restore_broadcast_start_head(restore_start_head)
        handle_media_init_part(part, parts)
        parts.append(part)
    return sabr_stream, rh, received_segments(parts, audio_selector), received_segments(parts, video_selector)


class TestBroadcastEnd:
    @pytest.mark.parametrize('extra_ms, end', [
        (6000, START_HEAD + 3),
        # Rounded up to whole segments
        (5000, START_HEAD + 3),
        (1, START_HEAD + 1),
        (0, START_HEAD),
    ])
    @mock_time
    def test_stops_at_end_segment(self, logger, client_info, extra_ms, end):
        # The whole stream is in the DVR window
        sabr_stream, rh, audio, video = download(logger, client_info, extra_ms, advertised_min_segment=1)

        expected = list(range(1, end + 1))
        assert audio == expected
        assert video == expected
        assert sabr_stream.broadcast_start_head_sequence_number == START_HEAD
        assert sabr_stream.broadcast_end_sequence_number == end
        assert info_messages(logger) == [
            (f'Downloading until fragment {end}: {extra_ms / 1000:g} seconds after fragment {START_HEAD}, '
             f'the latest when the download started'),
            f'Reached fragment {end}; ending the download',
        ]
        # Stopped requesting at the end segment, well before the end of the broadcast
        assert len(rh.request_history) <= end

    @mock_time
    def test_no_limit(self, logger, client_info):
        sabr_stream, _, audio, video = download(logger, client_info, None, advertised_min_segment=1)

        expected = list(range(1, TOTAL_SEGMENTS + 1))
        assert audio == expected
        assert video == expected
        assert sabr_stream.broadcast_end_sequence_number is None
        assert not any(msg.startswith(('Downloading until', 'Reached fragment')) for msg in info_messages(logger))

    @mock_time
    def test_restored_start_head(self, logger, client_info):
        # Resuming a download that first started when segment 5 was the broadcast head
        sabr_stream, _, audio, video = download(
            logger, client_info, 6000, restore_start_head=5, advertised_min_segment=1)

        expected = list(range(1, 5 + 3 + 1))
        assert audio == expected
        assert video == expected
        assert sabr_stream.broadcast_start_head_sequence_number == 5
        assert info_messages(logger)[0] == (
            'Downloading until fragment 8: 6 seconds after fragment 5, the latest when the download first started')

    @mock_time
    def test_waits_for_deep_rewind(self, logger, client_info):
        # DVR disabled: segments 1-6 are only available through deep rewind
        _, _, audio, video = download(logger, client_info, 6000, enable_broadcast_deep_rewind=True)

        expected = list(range(1, START_HEAD + 3 + 1))
        assert audio == expected
        assert video == expected
        messages = info_messages(logger)
        assert messages.index('Deep rewind finished: the download is now continuous from the start of the stream') < (
            messages.index(f'Reached fragment {START_HEAD + 3}; ending the download'))

    @mock_time
    def test_deep_rewind_refused(self, logger, client_info):
        sabr_stream, _, audio, video = download(
            logger, client_info, 6000, enable_broadcast_deep_rewind=True, ignore_rewind=True)

        expected = list(range(START_HEAD, START_HEAD + 3 + 1))
        assert audio == expected
        assert video == expected
        assert sabr_stream._deep_rewind_state is DeepRewindState.GAVE_UP
        assert any(
            msg.startswith(f'Deep rewind stopped: YouTube did not return any older segments in the last '
                           f'{DEFAULT_DEEP_REWIND_MAX_STALLED_REQUESTS} requests')
            for msg in warning_messages(logger))
        assert f'Reached fragment {START_HEAD + 3}; ending the download' in info_messages(logger)

    @mock_time
    def test_skipped_past_end(self, logger, client_info):
        # The download falls behind and YouTube moves it past the end segment: it must still end
        _, rh, audio, video = download(
            logger, client_info, 6000, profile_class=FallBehindLiveAVProfile,
            fall_behind_at_request=3, fall_behind_sec=20)

        end = START_HEAD + 3
        assert audio and max(audio) < end
        assert video == audio
        assert any(
            msg.startswith('Skipping part of the stream') and msg.endswith('This part will be missing from the download.')
            for msg in warning_messages(logger))
        assert f'Reached fragment {end}; ending the download' in info_messages(logger)
        assert len(rh.request_history) < TOTAL_SEGMENTS

    @mock_time
    def test_skipped_past_end_deep_rewind(self, logger, client_info):
        _, _, audio, video = download(
            logger, client_info, 6000, profile_class=FallBehindLiveAVProfile, enable_broadcast_deep_rewind=True,
            fall_behind_at_request=3, fall_behind_sec=20)

        expected = list(range(1, START_HEAD + 3 + 1))
        assert audio == expected
        assert video == expected

    def test_negative_extra_duration(self, logger, client_info):
        with pytest.raises(ValueError, match='broadcast_extra_duration_ms must be greater than or equal to 0'):
            setup_sabr_stream_av(
                client_info=client_info, logger=logger, url=VALID_LIVE_URL, broadcast_extra_duration_ms=-1)
