import os

CONFIG = {
    # Login page
    "login_url": os.getenv("TRADEFLOW_LOGIN_URL", "https://www.tradeflow.net/Login.jsp"),
    "username_selector": "#userID",
    "password_selector": "input[name='password']",
    "submit_selector": "input[name='LoginButton']",
    
    "force_login_selector": "input[name='forceLoginButton']",
    "force_login_retry_ms": 5_000,
    "force_login_max_clicks": 3,
    "login_settle_ms": 1_500,
    "logout_text": "Logout",
    "logged_in_selector": "",
    "error_selector": "",
    "timeout_ms": 30_000,

    # switch the organisation to Gap Inc
    "org_select_selector": "select[name='orgCode']",
    "org_label": "Gap Inc",
    "product_centre_text": "Product Management Centre",
    "centre_home_selector": "#PCHOME",
    "search_box_selector": "input[name='quickSearchValue']",
    "hs_code_value_selector": "[id='itemclassification.hsnumber']",
    "hs_code_span_selector": "#hscode_span",
    "search_timeout_ms": 30_000,
    "typing_delay_ms": 40,  # pause between key presses when typing the Style#
    # Only use an HS code if the result page shows the Style# that was searched
    "check_style_on_page": True,
    # wait for hscode
    "result_wait_ms": 10_000,
    # Search a style again
    "retries": 1,
}

LOGIN_REQUIRED = ("login_url", "username_selector", "password_selector", "submit_selector")
SEARCH_REQUIRED = ("org_select_selector", "org_label", "product_centre_text", "search_box_selector",
                   "hs_code_span_selector")


def missing_settings(keys: tuple[str, ...]) -> list[str]:
    return [key for key in keys if not CONFIG[key]]
