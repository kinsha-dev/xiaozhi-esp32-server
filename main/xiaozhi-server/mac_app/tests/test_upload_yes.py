import asyncio
from unittest import mock

from core.handle import receiveAudioHandle as receive
from plugins_func.functions import mac_control as mc


def test_only_a_plain_yes_confirms_a_waiting_upload():
    mc._pending.clear()
    assert not mc.is_upload_yes("yes")
    mc._create_pending("upload_clip", {}, "p")
    for said in ("yes", "Yes, confirm.", "go ahead", '{"speaker": "A", "content": "Yes."}'):
        assert mc.is_upload_yes(said), said
    for said in ("no", "yes but not that one", "do not do it", "upload clip 2", ""):
        assert not mc.is_upload_yes(said), said
    mc._pending[max(mc._pending)]["expires"] = 0
    assert not mc.is_upload_yes("yes")
    mc._create_pending("playlist_digest", {}, "p")
    assert mc.is_upload_yes("yes")
    mc._create_pending("mac", {}, "p")  # other risky actions keep going through the model
    assert not mc.is_upload_yes("yes")
    mc._pending.clear()


def test_a_typed_yes_confirms_without_the_model():
    mc._pending.clear()
    mc._create_pending("upload_clip", {}, "p")
    conn = mock.MagicMock(client_listen_mode="manual", need_bind=False, max_output_size=0, client_is_speaking=False)
    conn.executor.submit.side_effect = lambda job: job()
    with mock.patch.object(receive, "send_stt_message", new=mock.AsyncMock()), \
         mock.patch.object(receive, "speak_txt") as speak, \
         mock.patch.object(receive, "handle_user_intent", new=mock.AsyncMock()) as intent, \
         mock.patch.object(mc, "confirm_action", return_value=mock.Mock(response="On it.")), \
         mock.patch("core.utils.audio_device.is_board", return_value=False), \
         mock.patch("plugins_func.functions.history_log.record"):
        asyncio.run(receive.startToChat(conn, "yes"))
    speak.assert_called_once_with(conn, "On it.")
    intent.assert_not_called()
    conn.chat.assert_not_called()
    mc._pending.clear()
