import os

CONFIG = {
    # Login page
    "login_url": os.getenv("TRADEFLOW_LOGIN_URL", "https://www.tradeflow.net/Login.jsp"),
    "username_selector": "#userID",
    "password_selector": "input[name='password']",
    "submit_selector": "input[name='LoginButton']",
    
    "force_login_selector": "input[name='forceLoginButton']",
    "logged_in_selector": "",
    "error_selector": "",
    "timeout_ms": 30_000,
}

LOGIN_REQUIRED = ("login_url", "username_selector", "password_selector", "submit_selector")
SEARCH_REQUIRED = ("search_box_selector", "hs_code_selector")


def missing_settings(keys: tuple[str, ...]) -> list[str]:
    return [key for key in keys if not CONFIG[key]]
