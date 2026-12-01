"""Live checks through the tunnel (no credentials needed): the UI exists, the API and the socket demand a sign-in."""
import asyncio
import os

import httpx
import websockets

D = os.environ.get("DOMAIN", "jainosoft.com")
c = httpx.Client(timeout=30, follow_redirects=False)


def test_session_signed_out():
    r = c.get(f"https://voice.{D}/api/session")
    assert r.status_code == 200 and r.json()["user"] is None and r.json()["slo"]["target_ms"] > 0


def test_api_needs_sign_in():
    assert c.get(f"https://voice.{D}/api/turns").status_code == 401
    assert c.get(f"https://voice.{D}/api/slo").status_code == 401


def test_login_goes_to_keycloak():
    r = c.get(f"https://voice.{D}/login")
    assert r.status_code in (302, 307) and "client_id=voice" in r.headers["location"]


def test_socket_refuses_anonymous_and_bad_tokens():
    async def go(url):
        try:
            async with websockets.connect(url, open_timeout=30) as w:
                await asyncio.wait_for(w.recv(), 10)
        except Exception as e:
            return str(e)
        return "accepted"
    for url in (f"wss://voice.{D}/ws", f"wss://voice.{D}/ws?token=not-a-jwt"):
        assert "4401" in asyncio.run(go(url)), url


def test_worklet_served():
    r = c.get(f"https://voice.{D}/capture-worklet.js")
    assert r.status_code == 200 and "registerProcessor" in r.text
