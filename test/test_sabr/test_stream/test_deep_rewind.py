from __future__ import annotations

import time

from yt_dlp.extractor.youtube._proto.videostreaming import FormatId, VideoPlaybackAbrRequest
from yt_dlp.extractor.youtube._streaming.sabr.models import ConsumedRange, InitializedFormat
from yt_dlp.extractor.youtube._streaming.sabr.part import MediaSegmentEndSabrPart
from yt_dlp.extractor.youtube._streaming.sabr.stream import (
    DEFAULT_DEEP_REWIND_MAX_STALLED_REQUESTS,
    DEFAULT_MAX_REWIND_TIME_MS,
    DeepRewindState,
)
from test.test_sabr.test_stream.helpers import (
    VALID_LIVE_URL,
    LiveAVProfile,
    collect_parts,
    mock_time,
    setup_sabr_stream_av,
)

SEGMENT_TARGET_DURATION_MS = 2000


class DeepRewindLiveAVProfile(LiveAVProfile):
    """
    Live profile where segments from before the advertised DVR window still exist on the server.

    This models the server behaviour that deep rewind relies on (it is not verified against YouTube):
    if the last buffered range of a format that contains the player time is a deep rewind range
    (no start segment), the server continues from the segment after that range's end segment.

    Options, in addition to LiveAVProfile:
    - advertised_min_segment: first segment advertised by the LIVE_METADATA min seekable time.
        An int, or a callable taking the request number. Defaults to the first live segment (DVR disabled).
    - ignore_rewind: the server ignores deep rewind ranges.
    - all_available: every segment is available and the head is the last segment (e.g. post-live).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._request_number = 0
        self._vpabr = None
        self._forced_segment = None

    def advertised_min_segment(self):
        value = self.options.get('advertised_min_segment')
        if callable(value):
            return value(self._request_number)
        return value if value is not None else self.first_live_segment

    def live_head_segment(self) -> int:
        if self.options.get('all_available'):
            return self.last_segment_number
        return super().live_head_segment()

    def generate_live_metadata(self, current_segment: int):
        live_metadata = super().generate_live_metadata(current_segment)
        live_metadata.min_seekable_time_ticks = self.segment_start_ms(self.advertised_min_segment())
        return live_metadata

    def buffered_segments(self, vpabr: VideoPlaybackAbrRequest, total_segments: int, format_id: FormatId):
        return {
            segment_index
            for buffered_range in vpabr.buffered_ranges
            if buffered_range.format_id == format_id and buffered_range.start_segment_index is not None
            for segment_index in range(
                buffered_range.start_segment_index,
                min(buffered_range.start_segment_index + total_segments - 1, buffered_range.end_segment_index) + 1)
        }

    def rewind_after_segment(self, format_id: FormatId):
        player_time_ms = self._vpabr.client_abr_state.player_time_ms
        matching = [
            br for br in self._vpabr.buffered_ranges
            if br.format_id == format_id and br.start_time_ms <= player_time_ms <= br.start_time_ms + br.duration_ms]
        if matching and matching[-1].start_segment_index is None:
            return matching[-1].end_segment_index
        return None

    def get_parts(self, vpabr, url, request_number):
        self._request_number = request_number
        self._vpabr = vpabr
        return super().get_parts(vpabr, url, request_number)

    def generate_media_segments(self, buffered_segments, player_time_ms, start_header_id, format_id):
        rewind_after = None
        if format_id is not None and not self.options.get('ignore_rewind'):
            rewind_after = self.rewind_after_segment(format_id)
        if rewind_after is None:
            return super().generate_media_segments(buffered_segments, player_time_ms, start_header_id, format_id)

        self._forced_segment = next((
            sequence_number
            for sequence_number in range(max(rewind_after + 1, self.start_segment_number), self.live_head_segment() + 1)
            if sequence_number not in buffered_segments), None)
        if self._forced_segment is None:
            return []
        try:
            return super().generate_media_segments(buffered_segments, player_time_ms, start_header_id, format_id)
        finally:
            self._forced_segment = None

    def next_segment(self, buffered_segments, player_time_ms):
        if self._forced_segment is not None:
            return self._forced_segment
        # Outside deep rewind, never serve segments from before the advertised DVR window
        unavailable = set(range(self.start_segment_number, self.advertised_min_segment()))
        if not self.options.get('all_available'):
            return super().next_segment(buffered_segments | unavailable, player_time_ms)
        for sequence_number in range(self.start_segment_number, self.last_segment_number + 1):
            if sequence_number in buffered_segments or sequence_number in unavailable:
                continue
            start_ms = self.segment_start_ms(sequence_number)
            if start_ms - self.segment_target_duration_ms <= player_time_ms <= start_ms + self.segment_target_duration_ms:
                return sequence_number
        return None


def received_segments(parts, selector):
    numbers = [
        part.sequence_number for part in parts
        if isinstance(part, MediaSegmentEndSabrPart) and part.format_selector is selector]
    assert len(numbers) == len(set(numbers)), f'duplicate segments received: {numbers}'
    return sorted(numbers)


def warning_messages(logger):
    return [call.args[0] for call in logger.warning.call_args_list]


def info_messages(logger):
    return [call.args[0] for call in logger.info.call_args_list]


def test_max_rewind_time():
    # 7 days minus 1 hour leeway
    assert DEFAULT_MAX_REWIND_TIME_MS == (7 * 24 - 1) * 3600 * 1000


class TestDeepRewind:
    @mock_time
    def test_live_dvr_disabled(self, logger, client_info):
        # Stream has DVR disabled: segments 1-6 were broadcast before we joined and are not advertised.
        # Deep rewind should fetch them, and the rest of the live stream should continue as normal.
        total_segments = 20
        profile = DeepRewindLiveAVProfile({
            'total_segments': total_segments,
            'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
            'dvr_segments': 6,
        })
        sabr_stream, _, (audio_selector, video_selector) = setup_sabr_stream_av(
            sabr_response_processor=profile,
            client_info=client_info,
            logger=logger,
            url=VALID_LIVE_URL,
            broadcast_segment_target_duration_sec=SEGMENT_TARGET_DURATION_MS // 1000,
            enable_broadcast_deep_rewind=True,
        )
        parts = collect_parts(sabr_stream)

        expected = list(range(1, total_segments + 1))
        assert received_segments(parts, audio_selector) == expected
        assert received_segments(parts, video_selector) == expected

        assert 'Deep rewind: requesting segments from the start of the stream' in info_messages(logger)
        assert 'Deep rewind finished: the download is now continuous from the start of the stream' in info_messages(logger)
        assert sabr_stream._deep_rewind_state is DeepRewindState.IDLE
        assert not any(msg.startswith('Deep rewind stopped') for msg in warning_messages(logger))
        # Joining at the live edge is not a skipped part of the stream
        assert not any(msg.startswith('Skipping part of the stream') for msg in warning_messages(logger))

    @mock_time
    def test_live_dvr_disabled_rewind_disabled(self, logger, client_info):
        # Without deep rewind, the download starts from the live edge
        total_segments = 20
        profile = DeepRewindLiveAVProfile({
            'total_segments': total_segments,
            'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
            'dvr_segments': 6,
        })
        sabr_stream, _, (audio_selector, video_selector) = setup_sabr_stream_av(
            sabr_response_processor=profile,
            client_info=client_info,
            logger=logger,
            url=VALID_LIVE_URL,
            broadcast_segment_target_duration_sec=SEGMENT_TARGET_DURATION_MS // 1000,
        )
        parts = collect_parts(sabr_stream)

        expected = list(range(7, total_segments + 1))
        assert received_segments(parts, audio_selector) == expected
        assert received_segments(parts, video_selector) == expected
        assert not any('Deep rewind' in msg for msg in info_messages(logger))
        assert not any(msg.startswith('Skipping part of the stream') for msg in warning_messages(logger))

    @mock_time
    def test_live_server_refuses_rewind(self, logger, client_info):
        # If the server never returns older segments, deep rewind should give up
        # and the download should continue and end normally.
        total_segments = 20
        profile = DeepRewindLiveAVProfile({
            'total_segments': total_segments,
            'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
            'dvr_segments': 6,
            'ignore_rewind': True,
        })
        sabr_stream, _, (audio_selector, video_selector) = setup_sabr_stream_av(
            sabr_response_processor=profile,
            client_info=client_info,
            logger=logger,
            url=VALID_LIVE_URL,
            broadcast_segment_target_duration_sec=SEGMENT_TARGET_DURATION_MS // 1000,
            enable_broadcast_deep_rewind=True,
        )
        parts = collect_parts(sabr_stream)

        expected = list(range(7, total_segments + 1))
        assert received_segments(parts, audio_selector) == expected
        assert received_segments(parts, video_selector) == expected

        assert sabr_stream._deep_rewind_state is DeepRewindState.GAVE_UP
        assert (
            f'Deep rewind stopped: YouTube did not return any older segments in the last '
            f'{DEFAULT_DEEP_REWIND_MAX_STALLED_REQUESTS} requests. The earlier part of the stream will be missing; '
            f'run the same command again later to retry.') in warning_messages(logger)

    @mock_time
    def test_post_live_dvr_disabled(self, logger, client_info):
        # Post-live: the player time reaches the head straight away.
        # The stream must not be considered ended until deep rewind has fetched the older segments.
        total_segments = 12
        profile = DeepRewindLiveAVProfile({
            'total_segments': total_segments,
            'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
            'dvr_segments': 6,
            'all_available': True,
        })
        sabr_stream, _, (audio_selector, video_selector) = setup_sabr_stream_av(
            sabr_response_processor=profile,
            client_info=client_info,
            logger=logger,
            url=VALID_LIVE_URL,
            broadcast_segment_target_duration_sec=SEGMENT_TARGET_DURATION_MS // 1000,
            post_live=True,
            enable_broadcast_deep_rewind=True,
        )
        parts = collect_parts(sabr_stream)

        expected = list(range(1, total_segments + 1))
        assert received_segments(parts, audio_selector) == expected
        assert received_segments(parts, video_selector) == expected
        logger.debug.assert_any_call('Skipping end of stream check; deep rewind is still in progress')
        assert 'Deep rewind finished: the download is now continuous from the start of the stream' in info_messages(logger)

    @mock_time
    def test_dvr_full_stream_does_not_rewind(self, logger, client_info):
        # The whole stream is in the DVR window, so there is nothing to rewind
        # and segment order validation should stay enabled.
        total_segments = 12
        profile = DeepRewindLiveAVProfile({
            'total_segments': total_segments,
            'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
            'dvr_segments': 6,
            'advertised_min_segment': 1,
        })
        sabr_stream, rh, (audio_selector, video_selector) = setup_sabr_stream_av(
            sabr_response_processor=profile,
            client_info=client_info,
            logger=logger,
            url=VALID_LIVE_URL,
            broadcast_segment_target_duration_sec=SEGMENT_TARGET_DURATION_MS // 1000,
            enable_broadcast_deep_rewind=True,
        )
        parts = collect_parts(sabr_stream)

        expected = list(range(1, total_segments + 1))
        assert received_segments(parts, audio_selector) == expected
        assert received_segments(parts, video_selector) == expected
        assert not any('Deep rewind' in msg for msg in info_messages(logger))
        # No deep rewind ranges were sent
        assert all(
            br.start_segment_index is not None
            for request in rh.request_history
            for br in request.vpabr.buffered_ranges)


class TestBroadcastSkipWarning:
    @mock_time
    def test_fell_behind_dvr_window(self, logger, client_info):
        # The DVR window moves past the download position mid-download;
        # the skipped part should be reported when it happens.
        total_segments = 20
        profile = DeepRewindLiveAVProfile({
            'total_segments': total_segments,
            'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS,
            'dvr_segments': 19,
            'all_available': True,
            'advertised_min_segment': lambda request_number: 1 if request_number < 6 else 10,
        })
        sabr_stream, _, (audio_selector, video_selector) = setup_sabr_stream_av(
            sabr_response_processor=profile,
            client_info=client_info,
            logger=logger,
            url=VALID_LIVE_URL,
            broadcast_segment_target_duration_sec=SEGMENT_TARGET_DURATION_MS // 1000,
        )
        parts = collect_parts(sabr_stream)

        expected = [1, 2, 3, 4, 5, *range(10, total_segments + 1)]
        assert received_segments(parts, audio_selector) == expected
        assert received_segments(parts, video_selector) == expected

        skip_warnings = [msg for msg in warning_messages(logger) if msg.startswith('Skipping part of the stream')]
        assert skip_warnings == [(
            'Skipping part of the stream from 9s to 18s (8s): YouTube no longer offers it, '
            'usually because the download fell behind the DVR window. This part will be missing from the download.')]

    def _stream_with_downloaded_range(self, logger, client_info, **kwargs):
        sabr_stream, _, _ = setup_sabr_stream_av(
            client_info=client_info,
            logger=logger,
            url=VALID_LIVE_URL,
            broadcast_segment_target_duration_sec=SEGMENT_TARGET_DURATION_MS // 1000,
            **kwargs,
        )
        izf = InitializedFormat(
            format_id=FormatId(itag=140), video_id='video_id',
            consumed_ranges=[ConsumedRange(
                start_time_ms=0, duration_ms=10000, start_sequence_number=1, end_sequence_number=5)])
        sabr_stream.processor.initialized_formats[str(izf.format_id)] = izf
        return sabr_stream

    @mock_time
    def test_not_reported_without_earlier_data(self, logger, client_info):
        sabr_stream = self._stream_with_downloaded_range(logger, client_info)
        # Nothing downloaded before 0ms: the download just starts later
        sabr_stream._report_broadcast_skip(0, 30000)
        # Less than a segment
        sabr_stream._report_broadcast_skip(10000, 11000)
        # Backwards
        sabr_stream._report_broadcast_skip(10000, 5000)
        logger.warning.assert_not_called()

    @mock_time
    def test_rate_limited(self, logger, client_info):
        sabr_stream = self._stream_with_downloaded_range(logger, client_info)
        sabr_stream._report_broadcast_skip(10000, 30000)
        assert warning_messages(logger) == [(
            'Skipping part of the stream from 10s to 30s (20s): YouTube no longer offers it, '
            'usually because the download fell behind the DVR window. This part will be missing from the download.')]

        # Within the warning interval: not reported straight away
        sabr_stream._report_broadcast_skip(32000, 42000)
        assert len(warning_messages(logger)) == 1

        time.sleep(61)
        sabr_stream._report_broadcast_skip(50000, 125000)
        assert warning_messages(logger)[1] == (
            'Skipping part of the stream totalling 1:25 in 2 places, most recently from 50s to 2:05: '
            'YouTube no longer offers it, usually because the download fell behind the DVR window. '
            'This part will be missing from the download.')

    @mock_time
    def test_mentions_deep_rewind(self, logger, client_info):
        sabr_stream = self._stream_with_downloaded_range(logger, client_info, enable_broadcast_deep_rewind=True)
        sabr_stream._report_broadcast_skip(10000, 30000)
        assert warning_messages(logger)[0].endswith('Deep rewind will try to download it.')
