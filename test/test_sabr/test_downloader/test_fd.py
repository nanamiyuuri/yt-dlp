import collections
import os
import time
from unittest import mock

import pytest
from yt_dlp import YoutubeDL
from yt_dlp.dependencies import protobug
from yt_dlp.downloader.sabr import SabrFD
from yt_dlp.downloader.sabr._state import SabrState, SabrStateFile
from yt_dlp.downloader.sabr._writer import SabrFDFormatWriter
from yt_dlp.utils import DownloadError
from test.test_sabr.test_stream.helpers import (
    DEFAULT_AUDIO_FORMAT,
    DEFAULT_VIDEO_FORMAT,
    VALID_LIVE_URL,
    VIDEO_PLAYBACK_USTREAMER_CONFIG,
    SabrRequestHandler,
    mock_time,
)
from test.test_sabr.test_stream.test_deep_rewind import SEGMENT_TARGET_DURATION_MS, DeepRewindLiveAVProfile


@pytest.mark.parametrize('requested_formats, expected', [
    ([{'protocol': 'sabr'}, {'protocol': 'sabr'}], True),
    ([{'protocol': 'http'}, {'protocol': 'https'}], False),
    ([{'protocol': 'http'}, {'protocol': 'sabr'}], False),
    (None, False),
], ids=['all sabr', 'no sabr', 'mixed protocols', 'none'])
def test_can_download_requested_formats(ydl, requested_formats, expected):
    fd = SabrFD(ydl, {})
    info_dict = {'requested_formats': requested_formats}
    assert fd.can_download(info_dict) is expected


@pytest.mark.parametrize('info_dict,expected', [
    ({'protocol': 'http'}, False),
    ({'protocol': 'sabr'}, True),
    ({}, False),
], ids=['not sabr', 'sabr', 'none'])
def test_can_download_single_format(ydl, info_dict, expected):
    fd = SabrFD(ydl, {})
    assert fd.can_download(info_dict) is expected


def _sabr_format(format_id, format_type, client_name, live_status='is_live'):
    return {
        'format_id': format_id,
        'protocol': 'sabr',
        'url': f'https://rr1---sn-test.googlevideo.com/videoplayback?sabr=1&c={client_name}',
        'acodec': 'none' if format_type == 'video' else 'mp4a.40.2',
        'vcodec': 'none' if format_type == 'audio' else 'avc1.4d401f',
        '_sabr_config': {
            'client_name': client_name,
            'client_info': {'client_name': client_name.upper(), 'client_version': '1.0'},
            'video_playback_ustreamer_config': 'AAAA',
            'live_status': live_status,
            'video_id': 'video_id',
            'itag': format_id,
            'reload_config_fn': lambda *_: None,
        },
    }


@pytest.mark.parametrize('requested_formats', [
    [_sabr_format('299', 'video', 'web'), _sabr_format('140', 'audio', 'android_vr')],
    [_sabr_format('299', 'video', 'web'), _sabr_format('140', 'audio', 'web'), _sabr_format('251', 'audio', 'web')],
], ids=['different clients', 'two audio formats'])
def test_live_formats_split_across_sessions_refused(ydl, filename, requested_formats):
    # Formats that would be downloaded one after another cannot be downloaded from a live stream
    fd = SabrFD(ydl, {})
    with pytest.raises(DownloadError, match='cannot be downloaded together from this live stream'):
        fd.real_download(filename, {'requested_formats': requested_formats})


def test_live_formats_split_error_message(ydl):
    fd = SabrFD(ydl, {})
    format_groups = {
        'web': {'live_status': 'is_live', 'formats': [{'display_name': '299', 'format_type': 'video'}]},
        'android_vr': {'live_status': 'is_live', 'formats': [{'display_name': '140', 'format_type': 'audio'}]},
    }
    with pytest.raises(DownloadError) as exc_info:
        fd._check_live_sessions(fd._plan_sessions(format_groups))
    assert 'They would be downloaded one after another (299 (web client) then 140 (android_vr client))' in str(exc_info.value)


@pytest.mark.parametrize('format_groups', [
    # audio and video from the same client: one session
    {'web': {'live_status': 'is_live', 'formats': [
        {'display_name': '299', 'format_type': 'video'}, {'display_name': '140', 'format_type': 'audio'}]}},
    # not live: running sessions one after another is fine
    {'web': {'live_status': 'post_live', 'formats': [{'display_name': '299', 'format_type': 'video'}]},
     'android_vr': {'live_status': 'post_live', 'formats': [{'display_name': '140', 'format_type': 'audio'}]}},
    {'web': {'live_status': 'not_live', 'formats': [{'display_name': '299', 'format_type': 'video'}]},
     'android_vr': {'live_status': 'not_live', 'formats': [{'display_name': '140', 'format_type': 'audio'}]}},
], ids=['live single session', 'post live', 'vod'])
def test_sessions_allowed(ydl, format_groups):
    fd = SabrFD(ydl, {})
    fd._check_live_sessions(fd._plan_sessions(format_groups))


def _mock_live_format(format_id, format_type, filepath, is_from_start):
    # A live format served by the mock server
    return {
        'format_id': str(format_id.itag),
        'protocol': 'sabr',
        'url': VALID_LIVE_URL,
        'ext': 'mp4',
        'filepath': filepath,
        'acodec': 'none' if format_type == 'video' else 'mp4a.40.2',
        'vcodec': 'none' if format_type == 'audio' else 'avc1.4d401f',
        'is_from_start': is_from_start,
        '_sabr_config': {
            'client_name': 'web',
            'client_info': {'client_name': 'WEB', 'client_version': '1.0'},
            'video_playback_ustreamer_config': VIDEO_PLAYBACK_USTREAMER_CONFIG,
            'live_status': 'is_live',
            'video_id': 'test_video_id',
            'itag': format_id.itag,
            'last_modified': format_id.lmt,
            'target_duration_sec': SEGMENT_TARGET_DURATION_MS // 1000,
            'reload_config_fn': lambda *_: None,
        },
    }


class InterruptOnceLiveAVProfile(DeepRewindLiveAVProfile):
    """Stops the download (as Ctrl+C twice would) at request interrupt_at_request, the first time it is reached"""

    def get_parts(self, vpabr, url, request_number):
        if request_number == self.options.get('interrupt_at_request') and not self.options.get('interrupted'):
            self.options['interrupted'] = True
            raise KeyboardInterrupt
        return super().get_parts(vpabr, url, request_number)


def _download_live(logger, filename, profile, youtube_args, is_from_start=True, finished_segments=None):
    """Download a live stream from the mock server with the SABR downloader.
    Records the segments each format finished in finished_segments (format id -> segment numbers)."""
    base = os.path.splitext(filename)[0]
    info_dict = {
        'requested_formats': [
            _mock_live_format(DEFAULT_VIDEO_FORMAT, 'video', f'{base}.f{DEFAULT_VIDEO_FORMAT.itag}.mp4', is_from_start),
            _mock_live_format(DEFAULT_AUDIO_FORMAT, 'audio', f'{base}.f{DEFAULT_AUDIO_FORMAT.itag}.mp4', is_from_start),
        ],
        '_filename': filename,
    }
    if finished_segments is None:
        finished_segments = collections.defaultdict(list)
    original_end_segment = SabrFDFormatWriter.end_segment

    def record_end_segment(writer, part):
        original_end_segment(writer, part)
        if not part.is_init_segment:
            finished_segments[int(writer.info_dict['format_id'])].append(part.sequence_number)

    params = {'logger': logger, 'noprogress': True, 'extractor_args': {'youtube': youtube_args}}
    with YoutubeDL(params) as ydl:
        rh = SabrRequestHandler(sabr_response_processor=profile)
        with (
            mock.patch.object(ydl, 'urlopen', rh.send),
            mock.patch.object(SabrFDFormatWriter, 'end_segment', autospec=True, side_effect=record_end_segment),
        ):
            SabrFD(ydl, ydl.params).real_download(filename, info_dict)
    return finished_segments


def _live_profile(profile_class=DeepRewindLiveAVProfile, **options):
    return profile_class({
        'total_segments': 30, 'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS, 'dvr_segments': 6, **options})


def _messages(logger):
    return [call.args[0] for method in (logger.debug, logger.info, logger.warning) for call in method.call_args_list]


@mock_time
def test_deep_rewind_messages_without_live_from_start(logger, filename):
    _download_live(logger, filename, _live_profile(), {'enable_live_deep_rewind': ['true']}, is_from_start=False)

    messages = _messages(logger)
    assert any(msg.endswith('Enabled broadcast deep rewind. This feature is under development and experimental. '
                            'Unexpected behavior may occur and the integrity of the downloaded files cannot be guaranteed.')
               for msg in messages)
    assert (
        '[download] Deep rewind will download any part of the stream skipped after the download starts; '
        'pass --live-from-start to download the stream from the beginning') in messages
    assert not any('has no effect' in msg for msg in messages)


# Segment 7 is the latest when the download starts; 6 seconds is 3 segments of 2 seconds
LIVE_EXTRA_SECS_ARGS = {'live_from_start_extra_secs': ['6']}


class TestLiveFromStartExtraSecs:
    @mock_time
    def test_stops_after_extra_secs(self, logger, filename):
        finished = _download_live(logger, filename, _live_profile(advertised_min_segment=1), LIVE_EXTRA_SECS_ARGS)

        expected = list(range(1, 7 + 3 + 1))
        assert finished == {DEFAULT_VIDEO_FORMAT.itag: expected, DEFAULT_AUDIO_FORMAT.itag: expected}
        assert '[sabr:stream] Reached fragment 10; ending the download' in _messages(logger)

    @pytest.mark.parametrize('youtube_args', [
        {},
        {'live_from_start_extra_secs': ['-1']},
        {'live_from_start_extra_secs': ['abc']},
        {'live_from_start_extra_secs': ['inf']},
    ], ids=['not set', 'negative', 'not a number', 'infinite'])
    @mock_time
    def test_no_limit(self, logger, filename, youtube_args):
        finished = _download_live(logger, filename, _live_profile(advertised_min_segment=1), youtube_args)

        expected = list(range(1, 30 + 1))
        assert finished == {DEFAULT_VIDEO_FORMAT.itag: expected, DEFAULT_AUDIO_FORMAT.itag: expected}

    @mock_time
    def test_not_used_without_live_from_start(self, logger, filename):
        finished = _download_live(
            logger, filename, _live_profile(advertised_min_segment=1), LIVE_EXTRA_SECS_ARGS, is_from_start=False)

        assert max(finished[DEFAULT_VIDEO_FORMAT.itag]) == 30
        assert not any('Downloading until fragment' in msg for msg in _messages(logger))

    @mock_time
    def test_resume_keeps_end(self, logger, filename):
        # The first run is stopped after a few requests; the second run starts 20 seconds (10 segments) later
        profile = _live_profile(InterruptOnceLiveAVProfile, advertised_min_segment=1, interrupt_at_request=4)
        finished = collections.defaultdict(list)
        with pytest.raises(KeyboardInterrupt):
            _download_live(logger, filename, profile, LIVE_EXTRA_SECS_ARGS, finished_segments=finished)
        first_run = dict(finished)
        assert max(first_run[DEFAULT_VIDEO_FORMAT.itag]) < 10

        base = os.path.splitext(filename)[0]
        state_file = SabrStateFile(f'{base}.f{DEFAULT_VIDEO_FORMAT.itag}.mp4', fd=None)
        assert protobug.loads(open(state_file.filename, 'rb').read(), SabrState).broadcast_start_head_sequence_number == 7

        time.sleep(20)
        _download_live(logger, filename, profile, LIVE_EXTRA_SECS_ARGS, finished_segments=finished)

        # Still ends 6 seconds after segment 7, not after the latest segment when the second run started
        expected = list(range(1, 7 + 3 + 1))
        assert sorted(finished[DEFAULT_VIDEO_FORMAT.itag]) == expected
        assert sorted(finished[DEFAULT_AUDIO_FORMAT.itag]) == expected
        assert (
            '[sabr:stream] Downloading until fragment 10: 6 seconds after fragment 7, '
            'the latest when the download first started') in _messages(logger)
