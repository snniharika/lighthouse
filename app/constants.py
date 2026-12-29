API_ABUSE_THRESHOLD = 100
API_ABUSE_WINDOW_SECONDS = 10


def _validate_channel_user_id(user_id: int) -> int:
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise ValueError("user_id must be a positive integer")
    return user_id


def user_event_channel(user_id: int) -> str:
    return f"events:user:{_validate_channel_user_id(user_id)}"


def user_alert_channel(user_id: int) -> str:
    return f"alerts:user:{_validate_channel_user_id(user_id)}"


def user_alert_summary_channel(user_id: int) -> str:
    return f"alert_summary:user:{_validate_channel_user_id(user_id)}"