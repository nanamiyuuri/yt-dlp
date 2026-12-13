import pytest
from yt_dlp.downloader.sabr import SabrFD
from yt_dlp.utils import DownloadError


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
