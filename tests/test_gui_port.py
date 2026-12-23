import prism_app_runner


def test_gui_port_search_starts_clear_of_macos_airplay():
    # macOS AirPlay Receiver owns 5000: a forwarded localhost:5000 shows a blank page.
    assert prism_app_runner._find_available_port("127.0.0.1") >= 5055
