import pytest

from test.helper import FakeYDL
from test.test_sabr.test_youtube_live_formats import VIDEO_ID, make_player_response
from yt_dlp.extractor import YoutubeIE
from yt_dlp.networking.exceptions import RequestError


class NoNetworkYDL(FakeYDL):
    def urlopen(self, req, *args, **kwargs):
        raise RequestError(f'Unexpected network request: {req!r}')


def player_response(client='web', **video_details):
    response = make_player_response(client)
    response['videoDetails'] = {'videoId': VIDEO_ID, 'title': 'test', **video_details}
    response['playabilityStatus'] = {'status': 'OK'}
    return response


def extract(player_responses):
    ydl = NoNetworkYDL({'live_from_start': True})
    ie = YoutubeIE(ydl)
    ie._initial_extract = lambda *args, **kwargs: (None, {}, None, False, player_responses, {})
    return ydl, ie._real_extract(f'https://www.youtube.com/watch?v={VIDEO_ID}')


LIVE = {'isLive': True, 'isLiveContent': True}


@pytest.mark.parametrize('video_details, live_status, expected', [
    pytest.param({**LIVE, 'isLiveDvrEnabled': True}, 'is_live', True, id='dvr_enabled'),
    pytest.param({**LIVE, 'isLiveDvrEnabled': False}, 'is_live', False, id='dvr_disabled'),
    # YouTube stops sending isLiveDvrEnabled when the stream ends
    pytest.param({'isLiveContent': True, 'isPostLiveDvr': True}, 'post_live', None, id='post_live'),
    pytest.param({'isLiveContent': False}, 'not_live', None, id='not_live'),
    pytest.param({**LIVE, 'isLiveDvrEnabled': 'false'}, 'is_live', None, id='not_a_boolean'),
])
def test_live_dvr_enabled(video_details, live_status, expected):
    ydl, info = extract([player_response(**video_details)])
    assert info['live_status'] == live_status
    assert info['live_dvr_enabled'] is expected
    assert ydl.evaluate_outtmpl('%(live_dvr_enabled)s', info) == ('NA' if expected is None else str(expected))


def test_live_dvr_enabled_from_any_client():
    _, info = extract([
        player_response('tv', **LIVE),
        player_response('web', **LIVE, isLiveDvrEnabled=False),
    ])
    assert info['live_dvr_enabled'] is False
