"""Flash marginalia must be announced, not colour-only.

Errors interrupt assistive technology (role="alert", assertive); success
and info notes are announced politely (role="status"). The category tag
stays visible text, so the kind of note never depends on colour alone.
"""


def _login_page_with_flash(client, category, message):
    with client.session_transaction() as sess:
        sess["_flashes"] = [(category, message)]
    return client.get("/login").get_data(as_text=True)


def test_error_flash_is_an_assertive_alert(client):
    html = _login_page_with_flash(client, "error", "Slot already taken.")
    assert 'class="flash flash-error"' in html
    assert 'role="alert"' in html
    assert 'aria-live="assertive"' in html
    assert "Slot already taken." in html


def test_success_flash_is_a_polite_status(client):
    html = _login_page_with_flash(client, "success", "Booking confirmed.")
    assert 'class="flash flash-success"' in html
    assert 'role="status"' in html
    assert 'aria-live="polite"' in html
    assert "Booking confirmed." in html
