import os
from unittest import mock

import pytest
from yt_dlp import YoutubeDL
from yt_dlp.downloader.sabr import SabrFD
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


def _mock_live_format(format_id, format_type, filepath):
    # A live format served by the mock server, downloaded from the live edge (without --live-from-start)
    return {
        'format_id': str(format_id.itag),
        'protocol': 'sabr',
        'url': VALID_LIVE_URL,
        'ext': 'mp4',
        'filepath': filepath,
        'acodec': 'none' if format_type == 'video' else 'mp4a.40.2',
        'vcodec': 'none' if format_type == 'audio' else 'avc1.4d401f',
        'is_from_start': False,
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


@mock_time
def test_deep_rewind_messages_without_live_from_start(logger, filename):
    base = os.path.splitext(filename)[0]
    info_dict = {
        'requested_formats': [
            _mock_live_format(DEFAULT_VIDEO_FORMAT, 'video', f'{base}.f{DEFAULT_VIDEO_FORMAT.itag}.mp4'),
            _mock_live_format(DEFAULT_AUDIO_FORMAT, 'audio', f'{base}.f{DEFAULT_AUDIO_FORMAT.itag}.mp4'),
        ],
        '_filename': filename,
    }
    profile = DeepRewindLiveAVProfile({
        'total_segments': 20, 'segment_target_duration_ms': SEGMENT_TARGET_DURATION_MS, 'dvr_segments': 6})
    params = {
        'logger': logger,
        'noprogress': True,
        'extractor_args': {'youtube': {'enable_live_deep_rewind': ['true']}},
    }
    with YoutubeDL(params) as ydl:
        rh = SabrRequestHandler(sabr_response_processor=profile)
        with mock.patch.object(ydl, 'urlopen', rh.send):
            SabrFD(ydl, ydl.params).real_download(filename, info_dict)

    messages = [call.args[0] for method in (logger.debug, logger.info, logger.warning) for call in method.call_args_list]
    assert any(msg.endswith('Enabled broadcast deep rewind. This feature is under development and experimental. '
                            'Unexpected behavior may occur and the integrity of the downloaded files cannot be guaranteed.')
               for msg in messages)
    assert (
        '[download] Deep rewind will download any part of the stream skipped after the download starts; '
        'pass --live-from-start to download the stream from the beginning') in messages
    assert not any('has no effect' in msg for msg in messages)
