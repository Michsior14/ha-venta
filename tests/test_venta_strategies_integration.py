"""Integration tests for Venta strategies using local servers."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import struct
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

from custom_components.venta.airsense_device import AirSenseDevice
from custom_components.venta.venta import (
    API_DEFINITIONS,
    VentaApiDefinition,
    VentaApiVersion,
    VentaApiVersionError,
    VentaDevice,
    VentaDeviceType,
)
from custom_components.venta.venta_strategy import (
    VentaApiHostDefinition,
    VentaHttpStrategy,
    VentaTcpStrategy,
)

MAC = "00:11:22:33:44:55"
HOST = "127.0.0.1"


def _payload(device_type: int, action: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a device response."""
    return {
        "Header": {"MacAdress": MAC, "DeviceType": device_type},
        "Action": action or {},
        "Info": {"Warnings": 0},
        "Measure": {"Temperature": 22.5},
    }


class MockVentaHttpServer:
    """Mock Venta HTTP server for the V2 and V3 APIs."""

    def __init__(self) -> None:
        """Initialize the server."""
        self.requests: list[dict[str, Any]] = []
        # How the V3 endpoints answer: "ok", "empty" (no Header) or "html".
        self.v3_mode = "ok"
        self.port = 0
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        """Start the server on a random free port."""
        app = web.Application()
        app.router.add_post("/datastructure", self._handle_v2)
        app.router.add_post("/api/telemetry", self._handle_v3)
        app.router.add_get("/sensordata.json", self._handle_v3)
        app.router.add_get("/settings.json", self._handle_settings)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, HOST, 0).start()
        self.port = self._runner.addresses[0][1]

    async def stop(self) -> None:
        """Stop the server."""
        if self._runner:
            await self._runner.cleanup()

    async def _record(self, request: web.Request) -> dict[str, Any]:
        """Record the request and return its decoded JSON body."""
        body: dict[str, Any] = {}
        if request.can_read_body:
            body = await request.json()
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "query": request.query_string,
                "body": body,
            }
        )
        return body

    async def _handle_v2(self, request: web.Request) -> web.Response:
        """Handle a V2 datastructure request, echoing the action."""
        body = await self._record(request)
        return web.json_response(_payload(1, body.get("Action")))

    async def _handle_v3(self, request: web.Request) -> web.Response:
        """Handle V3 telemetry and sensordata requests."""
        body = await self._record(request)
        if self.v3_mode == "empty":
            return web.json_response({})
        if self.v3_mode == "html":
            return web.Response(text="<html>Not found</html>", content_type="text/html")
        return web.json_response(_payload(500, body.get("Action")))

    async def _handle_settings(self, request: web.Request) -> web.Response:
        """Return a successful capability response without LED support."""
        await self._record(request)
        return web.json_response({"Settings": {}})


class MockVentaTcpServer:
    """Mock Venta TCP server for the V0 API."""

    def __init__(self) -> None:
        """Initialize the server."""
        # What the server does: "json", "no_json", "invalid_utf8", "close" or "reset".
        self.mode = "json"
        self.messages: list[str] = []
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        """Start the server on a random free port."""
        self._server = await asyncio.start_server(self._handle_client, HOST, 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Stop the server."""
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Handle a single request."""
        try:
            self.messages.append((await reader.read(4096)).decode())

            if self.mode == "json":
                writer.write(json.dumps(_payload(1, {"Power": True})).encode())
            elif self.mode == "no_json":
                writer.write(b"hello, this is not json")
            elif self.mode == "invalid_utf8":
                writer.write(b"\xff\xfe\xfd")
            elif self.mode == "reset":
                sock = writer.get_extra_info("socket")
                # A zero linger timeout makes close() send a RST instead of a FIN
                sock.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
            await writer.drain()
        finally:
            writer.close()


@pytest.fixture
async def http_server() -> AsyncIterator[MockVentaHttpServer]:
    """Run a mock HTTP server."""
    server = MockVentaHttpServer()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
async def tcp_server() -> AsyncIterator[MockVentaTcpServer]:
    """Run a mock TCP server."""
    server = MockVentaTcpServer()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
def closed_port() -> int:
    """Return a local port nothing is listening on."""
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def _device() -> VentaDevice:
    """Create a device pointing at localhost."""
    return VentaDevice(
        host=HOST, update_interval=timedelta(seconds=10), api_definition_id=None
    )


def _definition(version: VentaApiVersion, port: int) -> VentaApiDefinition:
    """Copy a real API definition, pointing it at another port."""
    definition = next(d for d in API_DEFINITIONS if d.version == version)
    return VentaApiDefinition(
        definition.version, definition.status, definition.action, port
    )


async def test_http_strategy(http_server: MockVentaHttpServer) -> None:
    """Test VentaHttpStrategy against a local HTTP server."""
    strategy = VentaHttpStrategy(VentaApiHostDefinition(HOST, http_server.port))

    response = await strategy.get_status("POST", "datastructure")
    assert response is not None
    assert response["Header"]["MacAdress"] == MAC

    response = await strategy.send_action(
        "POST", "datastructure", {"Action": {"Power": False}}
    )
    assert response is not None
    assert response["Action"]["Power"] is False

    assert [(r["method"], r["path"]) for r in http_server.requests] == [
        ("POST", "/datastructure"),
        ("POST", "/datastructure"),
    ]
    assert http_server.requests[1]["body"] == {"Action": {"Power": False}}


async def test_tcp_strategy(tcp_server: MockVentaTcpServer) -> None:
    """Test VentaTcpStrategy against a local TCP server."""
    strategy = VentaTcpStrategy(VentaApiHostDefinition(HOST, tcp_server.port))

    response = await strategy.get_status("GET", "Complete")
    assert response is not None
    assert response["Header"]["MacAdress"] == MAC

    request_line, length_line, body = tcp_server.messages[-1].split("\n", 2)
    assert request_line == "GET /Complete"
    assert length_line == f"Content-Length: {len(body)}"
    assert json.loads(body) == {
        "Header": {"Hash": "-42", "DeviceName": "HomeAssistant"}
    }

    response = await strategy.send_action("POST", "Action", {"Action": {"Power": True}})
    assert response is not None

    request_line, length_line, body = tcp_server.messages[-1].split("\n", 2)
    assert request_line == "POST /Action"
    assert length_line == f"Content-Length: {len(body)}"
    assert '"Action":{"Power":true}' in body


@pytest.mark.parametrize(
    ("mode", "log"),
    [
        ("no_json", "Malformed response"),
        ("invalid_utf8", "Unable to parse payload"),
        ("close", "Empty response"),
        ("reset", "Unable to receive payload"),
    ],
)
async def test_tcp_strategy_bad_responses(
    tcp_server: MockVentaTcpServer,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    log: str,
) -> None:
    """Test VentaTcpStrategy handles broken responses by returning None."""
    tcp_server.mode = mode
    strategy = VentaTcpStrategy(VentaApiHostDefinition(HOST, tcp_server.port))

    with caplog.at_level(logging.DEBUG, logger="custom_components.venta"):
        assert await strategy.get_status("GET", "Complete") is None

    assert log in caplog.text


async def test_device_v2(http_server: MockVentaHttpServer) -> None:
    """Test VentaDevice with the V2 HTTP API."""
    device = _device()
    device._set_api_definition(_definition(VentaApiVersion.V2, http_server.port))

    await device.init()

    assert device.mac == MAC
    assert device.device_type == VentaDeviceType.LP60
    assert (await device.status()).measure["Temperature"] == 22.5


async def test_device_v3_action(http_server: MockVentaHttpServer) -> None:
    """Test VentaDevice sends V3 actions to the set endpoint."""
    device = _device()
    device._set_api_definition(_definition(VentaApiVersion.V3, http_server.port))
    coordinator = MagicMock()
    coordinator.async_request_refresh = AsyncMock()

    await device.init()
    assert device.device_type == VentaDeviceType.AH5XX

    data = await device.action({"Action": {"Power": True}}, coordinator)

    assert data.action == {"Power": True}
    coordinator.async_request_refresh.assert_awaited_once()
    request = http_server.requests[-1]
    assert request["method"] == "POST"
    assert request["path"] == "/api/telemetry"
    assert request["query"] == "request=set"
    assert request["body"] == {"Action": {"Power": True}}


async def test_device_v3_sensordata_has_no_action(
    http_server: MockVentaHttpServer,
) -> None:
    """Test the read-only V3 sensordata definition."""
    definition = next(d for d in API_DEFINITIONS if d.status.url == "sensordata.json")
    device = AirSenseDevice(
        host=HOST, update_interval=timedelta(seconds=10), api_definition_id=None
    )
    device._set_api_definition(
        VentaApiDefinition(
            definition.version, definition.status, definition.action, http_server.port
        )
    )

    await device.init()

    assert device.mac == MAC
    assert [(r["method"], r["path"]) for r in http_server.requests] == [
        ("GET", "/sensordata.json")
    ]
    await device.status()
    assert [(r["method"], r["path"]) for r in http_server.requests[1:]] == [
        ("GET", "/sensordata.json"),
        ("GET", "/settings.json"),
    ]
    with pytest.raises(ValueError, match="not supported"):
        await device.action({"Action": {"Power": True}}, MagicMock())


async def test_device_v0(tcp_server: MockVentaTcpServer) -> None:
    """Test VentaDevice with the V0 TCP API sends its header after init."""
    device = _device()
    device._set_api_definition(_definition(VentaApiVersion.V0, tcp_server.port))

    await device.init()
    assert device.mac == MAC
    assert device.device_type == VentaDeviceType.LP60

    await device.status()

    header = json.loads(tcp_server.messages[-1].split("\n", 2)[2])["Header"]
    assert header["MacAddress"] == MAC
    assert header["DeviceType"] == VentaDeviceType.LP60.value


@pytest.mark.parametrize("v3_mode", ["ok", "empty", "html"])
async def test_detect_api_falls_back_to_v2(
    http_server: MockVentaHttpServer, closed_port: int, v3_mode: str
) -> None:
    """Test detection falls back to V2 when V3 and V0 do not work."""
    http_server.v3_mode = v3_mode
    v3_port = http_server.port if v3_mode != "ok" else closed_port
    ports = {
        VentaApiVersion.V3: v3_port,
        VentaApiVersion.V2: http_server.port,
        VentaApiVersion.V0: closed_port,
    }
    definitions = [
        VentaApiDefinition(d.version, d.status, d.action, ports[d.version])
        for d in API_DEFINITIONS
    ]

    device = _device()
    sleep = AsyncMock()
    with (
        patch("custom_components.venta.venta.API_DEFINITIONS", definitions),
        patch("custom_components.venta.venta.asyncio.sleep", sleep),
    ):
        await device.detect_api()

    assert device.api_version == VentaApiVersion.V2
    assert device.api_definition.id == "2/datastructure/datastructure"
    # Empty and non-JSON V3 answers were reached; refused connections skip the sleep
    assert sleep.await_count == (2 if v3_mode == "empty" else 0)


async def test_detect_api_nothing_reachable(closed_port: int) -> None:
    """Test detection fails when no API answers."""
    definitions = [
        VentaApiDefinition(d.version, d.status, d.action, closed_port)
        for d in API_DEFINITIONS
    ]
    device = _device()

    with patch("custom_components.venta.venta.API_DEFINITIONS", definitions):
        with pytest.raises(VentaApiVersionError):
            await device.detect_api()
