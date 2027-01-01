"""gtfs smoke: a synthetic feed renders at every size, and the hand-rolled
GTFS-RT protobuf reader pulls the right arrival out of a TripUpdates blob.

No network: the URL opener is patched to serve an in-memory GTFS zip built a
few minutes into the future, so the render always has something to paint.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import struct
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime, timedelta
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest
from flask.testing import FlaskClient

# The plugin's restricted opener (no file:// / ftp:// handlers) means
# patching ``urllib.request.urlopen`` no longer intercepts anything. Patch
# the OpenerDirector class instead: that catches every instance, including
# the separate module object the Flask app loads for the real render path.
_OPEN = "urllib.request.OpenerDirector.open"

_PLUGIN = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("gtfs_server", _PLUGIN / "server.py")
assert _spec and _spec.loader
gtfs_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gtfs_server)


def _feed(
    second_direction: str = "0",
    second_stop: bool = False,
    pad_header: bool = False,
    wheelchair: bool = False,
) -> bytes:
    """A one-stop, two-trip GTFS zip with arrivals 4 and 9 minutes out.

    ``second_direction`` puts the two trips on opposite ``direction_id``s.
    ``second_stop`` moves the second trip to a different station, which is
    what a two-stop board merges. ``pad_header`` writes the stops.txt header
    with a space around every name, the way some agencies export it.
    ``wheelchair`` adds trips.txt's wheelchair_accessible column: T1
    accessible (1), T2 not (2).
    """
    now = datetime.now(UTC)
    first = now + timedelta(minutes=4)
    second = now + timedelta(minutes=9)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("agency.txt", "agency_id,agency_name,agency_timezone\nT,Test,UTC\n")
        stops_header = "stop_id,stop_name,parent_station,stop_lat,stop_lon"
        if pad_header:
            stops_header = " stop_id , stop_name , parent_station , stop_lat , stop_lon "
        zf.writestr(
            "stops.txt",
            stops_header + "\n"
            "S1,Canal St,,40.7185,-74.0007\n"
            "S1N,Canal St North,S1,40.7185,-74.0007\n"
            "S2,Franklin St,,40.7193,-74.0067\n"
            "S2N,Franklin St North,S2,40.7193,-74.0067\n",
        )
        zf.writestr(
            "routes.txt",
            "route_id,route_short_name,route_long_name,route_type,route_color,route_text_color\n"
            "R1,A,Eighth Avenue Express,1,0039A6,FFFFFF\n",
        )
        trips = (
            "route_id,service_id,trip_id,trip_headsign,direction_id\n"
            "R1,ALL,T1,Inwood-207 St,0\n"
            f"R1,ALL,T2,Far Rockaway,{second_direction}\n"
        )
        if wheelchair:
            trips = (
                "route_id,service_id,trip_id,trip_headsign,direction_id,wheelchair_accessible\n"
                "R1,ALL,T1,Inwood-207 St,0,1\n"
                f"R1,ALL,T2,Far Rockaway,{second_direction},2\n"
            )
        zf.writestr("trips.txt", trips)
        zf.writestr(
            "stop_times.txt",
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            f"T1,{first:%H:%M:%S},{first:%H:%M:%S},S1N,1\n"
            f"T2,{second:%H:%M:%S},{second:%H:%M:%S},{'S2N' if second_stop else 'S1N'},1\n"
            # A row at a different stop, must not leak into the board.
            f"T1,{first:%H:%M:%S},{first:%H:%M:%S},S9,2\n",
        )
        zf.writestr(
            "calendar.txt",
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\n"
            "ALL,1,1,1,1,1,1,1,20000101,20990101\n",
        )
    return buf.getvalue()


class _FakeResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *a: object) -> bool:
        return False


@pytest.mark.parametrize("size", ["xs", "sm", "md", "lg"])
def test_gtfs_renders(client: FlaskClient, size: str) -> None:
    opts = '{"gtfs_url":"https://example.test/gtfs.zip","stop_id":"S1"}'
    feed = _feed()
    with patch(_OPEN, return_value=_FakeResp(feed)):
        resp = client.get(f"/_test/render?plugin=gtfs&size={size}&opts={opts}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-plugin="gtfs"' in body
    # Stop name and the first arrival's headsign came out of the zip.
    assert "Canal St" in body
    assert "Inwood-207 St" in body
    # The row at the other stop never made it into the board.
    assert "S9" not in body


# ----------------------------------------------------------------------
# GTFS-RT decoding
# ----------------------------------------------------------------------


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _tag(field: int, wire: int) -> bytes:
    return _varint(field << 3 | wire)


def _msg(field: int, payload: bytes) -> bytes:
    return _tag(field, 2) + _varint(len(payload)) + payload


def _str(field: int, text: str) -> bytes:
    return _msg(field, text.encode())


def _int(field: int, value: int) -> bytes:
    return _tag(field, 0) + _varint(value)


def _f32(field: int, value: float) -> bytes:
    return _tag(field, 5) + struct.pack("<f", value)


def _vehicle(trip_id: str, lat: float, lon: float, ts: int | None = None) -> bytes:
    """A VehiclePosition entity with a position but no stop sequence — the
    shape Adelaide Metro and many bus agencies publish."""
    body = _msg(1, _str(1, trip_id)) + _msg(2, _f32(1, lat) + _f32(2, lon))
    if ts is not None:
        body += _int(5, ts)
    return _msg(4, body)


def _trip_update(trip_id: str, stop_id: str, epoch: int, canceled: bool = False) -> bytes:
    trip = _str(1, trip_id) + (_int(4, 3) if canceled else b"")
    stu = _str(4, stop_id) + _msg(2, _int(2, epoch))
    return _msg(3, _msg(1, trip) + _msg(2, stu))


def test_decode_trip_updates_reads_arrival_times() -> None:
    feed = _msg(2, _trip_update("T1", "S1N", 1_800_000_000))
    assert gtfs_server._decode_trip_updates(feed, {"S1N"}) == {"T1|S1N": 1_800_000_000}


def test_decode_trip_updates_skips_other_stops_and_cancellations() -> None:
    feed = _msg(2, _trip_update("T1", "S2", 1_800_000_000)) + _msg(
        2, _trip_update("T2", "S1N", 1_800_000_100, canceled=True)
    )
    assert gtfs_server._decode_trip_updates(feed, {"S1N"}) == {}


def test_realtime_prediction_overrides_the_schedule() -> None:
    """An RT time for a trip wins over its scheduled time, and the MTA's
    'RT drops the block prefix' trip_id form still matches."""
    now = datetime.now(UTC)
    arrivals = [
        {
            "trip_id": "BLOCK-Weekday-00_077150_C..S04R",
            "stop_id": "S1N",
            "minutes": 9,
            "time": "",
            "live": False,
        }
    ]
    epoch = int((now + timedelta(minutes=3)).timestamp())
    live = gtfs_server._apply_realtime(arrivals, {"077150_C..S04R|S1N": epoch}, now)
    assert live is True
    assert arrivals[0]["minutes"] == 2  # 3 minutes out, floored to whole minutes
    assert arrivals[0]["live"] is True


def test_delay_is_signed_minutes_against_the_timetable() -> None:
    """Late is positive, early is negative, both measured off ``sched_epoch``."""
    now = datetime.now(UTC)
    scheduled = now + timedelta(minutes=10)

    def _arrival() -> list[dict[str, object]]:
        return [
            {
                "trip_id": "T1",
                "stop_id": "S1N",
                "minutes": 10,
                "sched_epoch": scheduled.timestamp(),
                "delay": 0,
                "live": False,
            }
        ]

    late = _arrival()
    gtfs_server._apply_realtime(
        late, {"T1|S1N": int((scheduled + timedelta(minutes=6)).timestamp())}, now
    )
    assert late[0]["delay"] == 6

    early = _arrival()
    gtfs_server._apply_realtime(
        early, {"T1|S1N": int((scheduled - timedelta(minutes=2)).timestamp())}, now
    )
    assert early[0]["delay"] == -2


@pytest.mark.parametrize(
    "scenario", ["mixed", "delayed", "on_time", "buses", "no_service", "cancellations"]
)
def test_demo_fixtures_render(client: FlaskClient, scenario: str) -> None:
    """``gtfs_url: demo:<name>`` paints a canned board with no network at all."""
    opts = f'{{"gtfs_url":"demo:{scenario}","stop_id":"ignored"}}'
    resp = client.get(f"/_test/render?plugin=gtfs&size=md&opts={opts}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-plugin="gtfs"' in body
    assert "error" not in body.lower() or "no demo fixture" not in body.lower()


def test_unknown_demo_fixture_lists_the_real_ones() -> None:
    out = gtfs_server._demo("nope", "")
    assert "No demo fixture 'nope'" in out["error"]
    assert "delayed" in out["error"]


def test_canceled_trips_are_flagged_not_dropped() -> None:
    """A cancelled trip keeps its row; silently leaving it at its scheduled
    time would read as a train you could still catch."""
    canceled: set[str] = set()
    feed = _msg(2, _trip_update("T9", "S1N", 1_800_000_000, canceled=True))
    assert gtfs_server._decode_trip_updates(feed, {"S1N"}, canceled) == {}
    assert canceled == {"T9"}

    now = datetime.now(UTC)
    arrivals = [{"trip_id": "T9", "stop_id": "S1N", "minutes": 6, "live": False}]
    gtfs_server._apply_realtime(arrivals, {}, now, canceled)
    assert arrivals[0]["canceled"] is True
    assert arrivals[0]["minutes"] == 6


def _alert(header: str, stop_id: str = "", route_id: str = "") -> bytes:
    translated = _msg(10, _msg(1, _str(1, header)))
    selector = b""
    if stop_id:
        selector += _msg(5, _str(5, stop_id))
    if route_id:
        selector += _msg(5, _str(2, route_id))
    return _msg(2, _msg(5, selector + translated))


def test_alerts_match_by_stop_route_or_agency_wide() -> None:
    feed = (
        _alert("Signal problems at Canal St", stop_id="S1N")
        + _alert("A running express", route_id="R1")
        + _alert("Elevator out at 14 St", stop_id="S99")
        + _alert("Reduced service system-wide")
    )
    found = gtfs_server._decode_alerts(feed, {"S1N"}, {"R1"})
    assert found == [
        "Signal problems at Canal St",
        "A running express",
        "Reduced service system-wide",
    ]


def test_nyct_extension_track_is_read() -> None:
    """The MTA ships track numbers as a proto extension (field 1001 on
    StopTimeUpdate). Unknown fields are just fields to the walker, so this
    needs no generated code — but it does need the right field numbers."""
    # NyctStopTimeUpdate{scheduled_track="A1", actual_track="A2"}
    nyct = _msg(1001, _str(1, "A1") + _str(2, "A2"))
    stu = _str(4, "S1N") + _msg(2, _int(2, 1_800_000_000)) + nyct
    feed = _msg(2, _msg(3, _msg(1, _str(1, "T1")) + _msg(2, stu)))

    tracks: dict[str, str] = {}
    times = gtfs_server._decode_trip_updates(feed, {"S1N"}, None, tracks)
    assert times == {"T1|S1N": 1_800_000_000}
    # Actual track wins over scheduled.
    assert tracks == {"T1|S1N": "A2"}


def test_track_lands_on_the_arrival() -> None:
    now = datetime.now(UTC)
    arrivals = [{"trip_id": "T1", "stop_id": "S1N", "minutes": 5, "live": False}]
    gtfs_server._apply_realtime(
        arrivals,
        {"T1|S1N": int((now + timedelta(minutes=4)).timestamp())},
        now,
        None,
        {"T1|S1N": "A2"},
    )
    assert arrivals[0]["track"] == "A2"


def test_two_stops_merge_onto_one_board(client: FlaskClient) -> None:
    """Both picks land on the same board, each row labelled with its stop."""
    digest = hashlib.sha1(b"https://example.test/gtfs.zip").hexdigest()[:16]
    opts = json.dumps(
        {
            "gtfs_url": "https://example.test/gtfs.zip",
            "stop": f"{digest}:S1",
            "stop_2": f"{digest}:S2",
        }
    )
    with patch(_OPEN, return_value=_FakeResp(_feed(second_stop=True))):
        body = client.get(f"/_test/render?plugin=gtfs&size=md&opts={quote(opts)}").get_data(
            as_text=True
        )
    assert "Inwood-207 St" in body  # from S1
    assert "Far Rockaway" in body  # from S2
    # The row data carries which station each train leaves from.
    assert "Canal St" in body
    assert "Franklin St" in body


def test_departure_basis_uses_the_later_time() -> None:
    """At a terminus the train sits before running back, so departure is the
    time you can actually board."""
    now = datetime.now(UTC)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    arrive = int((now + timedelta(minutes=10) - midnight).total_seconds())
    table = {
        "tz": "UTC",
        "stop_names": {"S1N": "Canal St"},
        "routes": {"R1": {"short": "A", "type": 1}},
        "trips": {"T1": ["R1", "Inwood-207 St", "0", "ALL", "S1N"]},
        "services": {"ALL": {"days": [1] * 7, "start": "", "end": "", "add": [], "rem": []}},
        "times": [["T1", arrive, 1, arrive + 300]],
    }
    by_arrival = gtfs_server._scheduled(table, now, 90, 0, "arrival")
    by_departure = gtfs_server._scheduled(table, now, 90, 0, "departure")
    assert by_arrival[0]["minutes"] == 9  # ~10 min out, floored
    assert by_departure[0]["minutes"] == 14  # five minutes later


def test_prune_drops_stale_feed_zips_and_keeps_fresh_ones(tmp_path: Path) -> None:
    """Feed zips are 5 MB each and re-downloaded on demand; nothing should
    keep one around forever."""
    import os

    old = tmp_path / "feed_abc.zip"
    fresh = tmp_path / "feed_def.zip"
    other = tmp_path / "rt_abc.json"
    for path in (old, fresh, other):
        path.write_bytes(b"x")
    stale = time.time() - gtfs_server.TIMETABLE_TTL_S * 2 - 10
    os.utime(old, (stale, stale))

    gtfs_server._prune(tmp_path)
    assert not old.exists()
    assert fresh.exists()
    # Small, short-TTL caches aren't the target and are left alone.
    assert other.exists()


def test_feed_stamp_is_read_from_the_header() -> None:
    """A stalled feed still serves confident predictions; the header's own
    timestamp is the only thing that says how old they are."""
    feed = _msg(1, _int(3, 1_800_000_000)) + _msg(2, _trip_update("T1", "S1N", 1))
    assert gtfs_server._feed_stamp(feed) == 1_800_000_000
    # A feed without a header timestamp reports nothing rather than lying.
    assert gtfs_server._feed_stamp(_msg(2, _trip_update("T1", "S1N", 1))) is None


def test_vehicle_positions_give_stops_away() -> None:
    # FeedEntity.vehicle=4, VehiclePosition{trip=1, current_stop_sequence=3}
    feed = _msg(2, _msg(4, _msg(1, _str(1, "T1")) + _int(3, 7)))
    assert gtfs_server._decode_vehicles(feed) == {"T1": {"seq": 7}}

    now = datetime.now(UTC)
    arrivals = [{"trip_id": "T1", "stop_id": "S1N", "minutes": 9, "seq": 10, "live": False}]
    gtfs_server._apply_realtime(
        arrivals,
        {"T1|S1N": int((now + timedelta(minutes=9)).timestamp())},
        now,
        None,
        None,
        {"T1": 7},
    )
    assert arrivals[0]["stops_away"] == 3


def test_vehicle_with_only_coordinates_gives_distance_to_the_stop() -> None:
    """Adelaide Metro's VehiclePositions carry a trip and a lat/lon, no
    current_stop_sequence, so the chip falls back to how far away it is."""
    # ~1.1 km north of Canal St North.
    feed = _msg(2, _vehicle("T1", 40.7285, -74.0007))
    decoded = gtfs_server._decode_vehicles(feed)
    assert decoded["T1"]["lat"] == pytest.approx(40.7285, abs=1e-4)
    assert decoded["T1"]["lon"] == pytest.approx(-74.0007, abs=1e-4)
    assert "seq" not in decoded["T1"]

    now = datetime.now(UTC)
    arrivals = [{"trip_id": "T1", "stop_id": "S1N", "minutes": 9, "seq": 10, "live": False}]
    live = gtfs_server._apply_realtime(
        arrivals, {}, now, None, None, decoded, {"S1N": [40.7185, -74.0007]}
    )
    assert live
    assert arrivals[0]["live"]
    assert 1050 <= arrivals[0]["distance_m"] <= 1170
    assert "stops_away" not in arrivals[0]


def test_stop_sequence_beats_distance_when_both_are_reported() -> None:
    now = datetime.now(UTC)
    arrivals = [{"trip_id": "T1", "stop_id": "S1N", "minutes": 9, "seq": 10, "live": False}]
    gtfs_server._apply_realtime(
        arrivals,
        {},
        now,
        None,
        None,
        {"T1": {"seq": 8, "lat": 40.7285, "lon": -74.0007}},
        {"S1N": [40.7185, -74.0007]},
    )
    assert arrivals[0]["stops_away"] == 2
    assert "distance_m" not in arrivals[0]


def test_stale_vehicle_report_earns_no_distance() -> None:
    """A bus whose radio dropped out an hour ago still sits in some feeds;
    its last known position says nothing about where it is now."""
    now = datetime.now(UTC)
    old = int(now.timestamp()) - gtfs_server.VEHICLE_MAX_AGE_S - 60
    arrivals = [{"trip_id": "T1", "stop_id": "S1N", "minutes": 9, "seq": 10, "live": False}]
    gtfs_server._apply_realtime(
        arrivals,
        {},
        now,
        None,
        None,
        {"T1": {"lat": 40.7285, "lon": -74.0007, "ts": old}},
        {"S1N": [40.7185, -74.0007]},
    )
    assert "distance_m" not in arrivals[0]
    assert not arrivals[0]["live"]


def test_distillate_keeps_stop_coordinates() -> None:
    table = gtfs_server._distil(_feed(), "S1")
    assert table["stop_coords"]["S1N"] == [40.7185, -74.0007]


def test_separate_vehicle_feed_lands_on_the_board(client: FlaskClient) -> None:
    """End to end: a standalone VehiclePositions URL beside the static zip,
    the way most agencies publish it, decorates the row it belongs to."""
    zip_body = _feed()
    vp_body = _msg(2, _vehicle("T1", 40.7285, -74.0007, int(time.time())))

    def open_(_self: object, req: object, *a: object, **kw: object) -> _FakeResp:
        url = getattr(req, "full_url", str(req))
        return _FakeResp(vp_body if "vehicle_positions" in url else zip_body)

    opts = json.dumps(
        {
            "gtfs_url": "https://example.test/gtfs.zip",
            "stop_id": "S1",
            "vehicles_url": "https://example.test/vehicle_positions",
            "show_stops_away": True,
        }
    )
    with patch(_OPEN, autospec=True, side_effect=open_):
        resp = client.get(f"/_test/render?plugin=gtfs&size=md&opts={quote(opts)}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert '"distance_m": 1' in body or '"distance_m":1' in body


def test_stops_away_ignores_a_vehicle_already_past_us() -> None:
    """A feed that has the train beyond our stop would otherwise produce a
    negative countdown."""
    now = datetime.now(UTC)
    arrivals = [{"trip_id": "T1", "stop_id": "S1N", "minutes": 4, "seq": 5, "live": False}]
    gtfs_server._apply_realtime(
        arrivals,
        {"T1|S1N": int((now + timedelta(minutes=4)).timestamp())},
        now,
        None,
        None,
        {"T1": 9},
    )
    assert "stops_away" not in arrivals[0]


def test_routes_option_filters_the_board(client: FlaskClient) -> None:
    opts = json.dumps({"gtfs_url": "https://example.test/gtfs.zip", "stop_id": "S1", "routes": "Q"})
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        body = client.get(f"/_test/render?plugin=gtfs&size=md&opts={quote(opts)}").get_data(
            as_text=True
        )
    # The fixture's only route is "A", so filtering to "Q" empties the board.
    assert "Inwood-207 St" not in body

    opts = json.dumps({"gtfs_url": "https://example.test/gtfs.zip", "stop_id": "S1", "routes": "a"})
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        body = client.get(f"/_test/render?plugin=gtfs&size=md&opts={quote(opts)}").get_data(
            as_text=True
        )
    # Case-insensitive, so "a" still matches route "A".
    assert "Inwood-207 St" in body


def test_alerts_rank_stop_specific_first() -> None:
    """Only one alert fits in the title bar, so the one naming this stop has
    to beat a route-wide notice that merely touches it."""
    feed = (
        _alert("Reduced service system-wide")
        + _alert("JFK AirTrain suspended", route_id="R1")
        + _alert("Signal problems at Canal St", stop_id="S1N")
    )
    assert gtfs_server._decode_alerts(feed, {"S1N"}, {"R1"})[0] == ("Signal problems at Canal St")


def test_alert_text_is_flattened_and_stripped_of_icon_markers() -> None:
    feed = _alert("[airplane icon] JFK AirTrain\nis  suspended", stop_id="S1N")
    assert gtfs_server._decode_alerts(feed, {"S1N"}, set()) == ["JFK AirTrain is suspended"]


def test_alerts_dedupe_identical_headers() -> None:
    """Agencies publish one alert per affected route, same text on each."""
    feed = _alert("Weekend service change", route_id="R1") + _alert(
        "Weekend service change", stop_id="S1N"
    )
    assert gtfs_server._decode_alerts(feed, {"S1N"}, {"R1"}) == ["Weekend service change"]


def test_failed_build_backs_off_instead_of_refetching(tmp_path: Path) -> None:
    """A broken feed must not re-download on every render tick."""
    err_path = tmp_path / "err_x.json"
    gtfs_server._write_error(err_path, "That URL didn't return a GTFS zip.")
    message, cooling = gtfs_server._read_error(err_path)
    assert message == "That URL didn't return a GTFS zip."
    assert cooling is True

    # Aged past the cooldown, the next render is allowed to retry.
    import os

    old = time.time() - gtfs_server.BUILD_RETRY_S - 1
    os.utime(err_path, (old, old))
    _message, cooling = gtfs_server._read_error(err_path)
    assert cooling is False


def test_failed_build_leaves_a_stale_timetable_intact(tmp_path: Path) -> None:
    """Errors go to their own file, so a feed that breaks doesn't wipe the
    last-known-good table out from under the board."""
    tt_path = tmp_path / "tt_x.json"
    err_path = tmp_path / "err_x.json"
    gtfs_server._write_json(tt_path, {"stop_name": "Canal St", "trips": {}})
    with patch.object(gtfs_server, "_feed_bytes", side_effect=zipfile.BadZipFile):
        gtfs_server._build("https://example.test/x.zip", "S1", tt_path, err_path)
    assert json.loads(tt_path.read_text())["stop_name"] == "Canal St"
    assert "GTFS zip" in gtfs_server._read_error(err_path)[0]


def test_direction_filter_keeps_one_direction(client: FlaskClient) -> None:
    opts = '{"gtfs_url":"https://example.test/gtfs.zip","stop_id":"S1","direction":"0"}'
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        resp = client.get(f"/_test/render?plugin=gtfs&size=md&opts={opts}")
    assert resp.status_code == 200
    # Both fixture trips are direction 0, so both survive; direction 1 empties
    # the board, which is the half that proves the filter is wired up.
    assert "Inwood-207 St" in resp.get_data(as_text=True)

    opts = '{"gtfs_url":"https://example.test/gtfs.zip","stop_id":"S1","direction":"1"}'
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        resp = client.get(f"/_test/render?plugin=gtfs&size=md&opts={opts}")
    assert "Inwood-207 St" not in resp.get_data(as_text=True)


def test_preset_supplies_all_three_urls() -> None:
    """A preset overrides the URL fields, so a half-filled cell can't end up
    pairing one agency's timetable with another's realtime feed."""
    gtfs, rt, alerts, vehicles = gtfs_server._preset_urls(
        "mta_ace", "https://stale.example/old.zip", "", "", "https://stale.example/vp"
    )
    assert gtfs.endswith("gtfs_subway.zip")
    assert rt.endswith("nyct%2Fgtfs-ace")
    assert "subway-alerts" in alerts
    # The MTA folds vehicles into the trip feed, so the preset blanks the
    # separate URL rather than leaving a stale custom one behind.
    assert vehicles == ""

    # "custom" leaves the user's own URLs untouched.
    assert gtfs_server._preset_urls("custom", "https://x.test/a.zip", "b", "c", "d") == (
        "https://x.test/a.zip",
        "b",
        "c",
        "d",
    )


def test_every_preset_is_offered_in_the_manifest() -> None:
    """The dropdown and the resolver must not drift apart."""
    manifest = json.loads((_PLUGIN / "plugin.json").read_text())
    option = next(o for o in manifest["cell_options"] if o["name"] == "preset")
    offered = {c["value"] for c in option["choices"]}
    assert offered == {"custom", *gtfs_server.PRESETS}


def test_stop_index_labels_carry_the_calling_routes() -> None:
    """A dropdown of eighteen identical "Canal St" rows would be no better
    than the text box, so labels have to disambiguate."""
    url = "https://example.test/gtfs.zip"
    index = gtfs_server._stop_index(_feed(), url, "Test Transit")
    # The platform (S1N) folds into its parent station (S1), one row.
    assert len(index) == 1
    assert index[0]["label"] == "Test Transit · Canal St (A) · S1"
    assert index[0]["value"].endswith(":S1")


def test_stop_choice_is_ignored_when_the_feed_changed() -> None:
    """The value carries a feed digest so a stop picked against one feed
    isn't silently looked up in another."""
    url = "https://example.test/gtfs.zip"
    value = gtfs_server._stop_index(_feed(), url)[0]["value"]
    assert gtfs_server._stop_from_choice(value, url) == "S1"
    assert gtfs_server._stop_from_choice(value, "https://other.test/gtfs.zip") == ""
    # A stop value saved by the build that encoded direction still resolves.
    assert gtfs_server._stop_from_choice(f"{value}:1", url) == "S1"


def test_stop_dropdown_falls_back_to_the_text_field(client: FlaskClient) -> None:
    """A pick from another feed must not shadow the Stop ID field."""
    opts = (
        '{"gtfs_url":"https://example.test/gtfs.zip","stop_id":"S1","stop":"deadbeefdeadbeef:S99"}'
    )
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        resp = client.get(f"/_test/render?plugin=gtfs&size=md&opts={opts}")
    assert resp.status_code == 200
    assert "Inwood-207 St" in resp.get_data(as_text=True)


def test_rendering_a_preset_warms_the_stop_index(tmp_path: Path) -> None:
    """The editor shouldn't be what discovers the index is cold, so a render
    on a preset feed kicks the build off the zip it downloads anyway."""
    preset_url = gtfs_server.PRESETS["bart"]["gtfs_url"]
    with patch.object(gtfs_server, "_start_build") as started:
        gtfs_server._warm_stop_index(preset_url, tmp_path)
    assert started.called

    # A custom feed isn't in the dropdown, so there's nothing to warm.
    with patch.object(gtfs_server, "_start_build") as started:
        gtfs_server._warm_stop_index("https://custom.test/gtfs.zip", tmp_path)
    assert not started.called


def test_choices_only_answers_stops(client: FlaskClient) -> None:
    with client.application.app_context():
        assert gtfs_server.choices("boards") == []
        # Cold cache: a sentinel, never an inline download.
        with patch.object(gtfs_server, "_start_build") as started:
            out = gtfs_server.choices("stops")
        assert started.called
        assert any("loading" in c["label"] for c in out)


def test_preset_renders_without_any_url_fields(client: FlaskClient) -> None:
    opts = '{"preset":"mta_ace","stop_id":"S1"}'
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        resp = client.get(f"/_test/render?plugin=gtfs&size=md&opts={opts}")
    assert resp.status_code == 200
    assert "Inwood-207 St" in resp.get_data(as_text=True)


# ----------------------------------------------------------------------
# URL safety
# ----------------------------------------------------------------------


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.test/f.zip", "/etc/passwd"])
def test_download_refuses_non_http_schemes(url: str) -> None:
    """Every URL here is user-supplied; urllib's default opener would happily
    read file:// off the Tesserae host and parse it."""
    with pytest.raises(ValueError, match="unsupported URL scheme"):
        gtfs_server._download(url, 1)


def test_file_url_in_the_admin_page_is_an_error_not_a_read(client: FlaskClient) -> None:
    resp = client.get("/plugins/gtfs/?feed_url=file:///etc/passwd")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "root:" not in body
    assert "Couldn&#39;t read the feed" in body


def test_widget_preview_resolves_dynamic_choices(client: FlaskClient) -> None:
    """``/_test/preview`` read the raw manifest, so every ``choices_from``
    dropdown rendered empty there — for any widget, not just this one."""
    app = client.application
    plugin_dir = app.config["PLUGIN_REGISTRY"].get("gtfs").data_dir
    plugin_dir.mkdir(parents=True, exist_ok=True)
    index = gtfs_server._stop_index(_feed(), "https://example.test/gtfs.zip", "Test Transit")
    for url in {spec["gtfs_url"] for spec in gtfs_server.PRESETS.values()}:
        digest = hashlib.sha1(url.encode()).hexdigest()[:16]
        (plugin_dir / f"stops3_{digest}.json").write_text(json.dumps({"stops": index}))

    opts = json.dumps({"preset": "mta_ace", "stop": "", "stop_id": ""})
    html = client.get(f"/_test/preview?widget=gtfs&opts={quote(opts)}").get_data(as_text=True)
    select = re.search(r'<select id="opt-stop".*?</select>', html, re.S)
    assert select is not None
    assert "Test Transit · Canal St" in select.group(0)
    # The preset's URLs show up filled and locked here too.
    tag = re.search(r'<input id="opt-rt_url".*?>', html, re.S)
    assert tag is not None
    assert "readonly" in tag.group(0)
    assert "gtfs-ace" in tag.group(0)


def test_cell_editor_shows_stops_and_locks_preset_urls(client: FlaskClient) -> None:
    """End-to-end through the real editor template: the Stop dropdown carries
    the index, and a chosen preset fills + locks the three URL fields."""
    from app.panel import Panel
    from app.state.page_store import Cell, Page

    app = client.application
    # Seed each preset feed's stop index in the plugin's data dir. Patching
    # the module object this test imported wouldn't work — the app loads its
    # own copy — and without a seed the editor would build the index for
    # real, i.e. hit the network from a unit test.
    plugin_dir = app.config["PLUGIN_REGISTRY"].get("gtfs").data_dir
    plugin_dir.mkdir(parents=True, exist_ok=True)
    index = gtfs_server._stop_index(_feed(), "https://example.test/gtfs.zip", "Test Transit")
    for url in {spec["gtfs_url"] for spec in gtfs_server.PRESETS.values()}:
        digest = hashlib.sha1(url.encode()).hexdigest()[:16]
        (plugin_dir / f"stops3_{digest}.json").write_text(json.dumps({"stops": index}))

    app.config["PAGE_STORE"].save(
        Page(
            id="gtfs-editor-test",
            name="t",
            panel=Panel(w=800, h=480),
            cells=[
                Cell(
                    id="c1",
                    plugin="gtfs",
                    x=0,
                    y=0,
                    w=800,
                    h=480,
                    options={"preset": "mta_ace", "stop": index[0]["value"]},
                )
            ],
        )
    )
    html = client.get("/pages/gtfs-editor-test").get_data(as_text=True)

    select = re.search(r'<select[^>]*name="opt_stop".*?</select>', html, re.S)
    assert select is not None
    assert "Test Transit · Canal St" in select.group(0)

    for field, expected in (
        ("opt_gtfs_url", "rrgtfsfeeds"),
        ("opt_rt_url", "gtfs-ace"),
        ("opt_alerts_url", "subway-alerts"),
        ("opt_vehicles_url", 'value=""'),
    ):
        tag = re.search(rf'<input[^>]*name="{field}"[^>]*>', html, re.S)
        assert tag is not None, field
        assert "readonly" in tag.group(0), field
        assert expected in tag.group(0), field


# ----------------------------------------------------------------------
# Admin page
# ----------------------------------------------------------------------


def test_stop_finder_searches_the_feed(client: FlaskClient) -> None:
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        resp = client.get("/plugins/gtfs/?feed_url=https://example.test/gtfs.zip&q=canal")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "S1N" in body
    assert "Canal St North" in body


def test_stop_finder_inspect_names_each_direction(client: FlaskClient) -> None:
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        resp = client.get("/plugins/gtfs/?feed_url=https://example.test/gtfs.zip&inspect=S1")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # The whole point of inspect: which headsigns sit behind direction_id 0.
    assert "Inwood-207 St" in body
    assert "Eighth Avenue Express" in body or "A" in body


def test_admin_page_is_not_an_open_url_fetcher(client: FlaskClient) -> None:
    """The finder turns a query arg into an outbound request, so an
    unauthenticated caller is held to the preset feeds."""
    # The suite runs with TESTING on, where the host installs no auth gate at
    # all; flip it off so this exercises a real deployment's path.
    client.application.config["TESTING"] = False
    try:
        with patch(_OPEN, return_value=_FakeResp(_feed())) as opened:
            resp = client.get("/plugins/gtfs/?feed_url=https://attacker.test/x.zip")
        assert resp.status_code == 200
        assert "Sign in to search a feed" in resp.get_data(as_text=True)
        assert not opened.called  # no request was made at all

        # A preset feed is a fixed, known host, so it stays usable.
        with patch(_OPEN, return_value=_FakeResp(_feed())) as opened:
            client.get(
                "/plugins/gtfs/?feed_url=" + quote(gtfs_server.PRESETS["bart"]["gtfs_url"], safe="")
            )
        assert opened.called
    finally:
        client.application.config["TESTING"] = True


def test_stop_finder_reports_a_bad_feed(client: FlaskClient) -> None:
    with patch(_OPEN, return_value=_FakeResp(b"not a zip")):
        resp = client.get("/plugins/gtfs/?feed_url=https://example.test/nope.zip")
    assert resp.status_code == 200
    assert "didn&#39;t return a GTFS zip" in resp.get_data(as_text=True)


def test_padded_header_row_still_finds_the_stop() -> None:
    """A stops.txt header padded with spaces still resolves the stop and
    its child platforms; the names are trimmed before rows are read."""
    table = gtfs_server._distil(_feed(pad_header=True), "S1")
    assert "S1N" in table["stop_ids"]
    assert table["stop_name"] == "Canal St"


def _arrivals(table: dict[str, object]) -> dict[str, dict[str, object]]:
    """The scheduled arrivals of a distillate, keyed by trip."""
    return {a["trip_id"]: a for a in gtfs_server._scheduled(table, datetime.now(UTC), 90, 0)}


def test_wheelchair_flag_rides_on_each_arrival() -> None:
    """trips.txt's wheelchair_accessible reaches every arrival with its own
    codes, so a board can mark the trips a wheelchair user can't take."""
    by_trip = _arrivals(gtfs_server._distil(_feed(wheelchair=True), "S1"))
    assert by_trip["T1"]["wheelchair_accessible"] == 1
    assert by_trip["T2"]["wheelchair_accessible"] == 2


def test_feed_without_the_wheelchair_column_reads_unknown() -> None:
    by_trip = _arrivals(gtfs_server._distil(_feed(), "S1"))
    assert {a["wheelchair_accessible"] for a in by_trip.values()} == {0}


def test_distillate_cached_before_the_wheelchair_field_still_renders() -> None:
    """A timetable built by an older version has five slots per trip; it
    reads as unknown until the 12-hour rebuild instead of failing."""
    table = gtfs_server._distil(_feed(wheelchair=True), "S1")
    table["trips"] = {tid: trip[:5] for tid, trip in table["trips"].items()}
    assert {a["wheelchair_accessible"] for a in _arrivals(table).values()} == {0}


def test_wheelchair_codes_outside_the_spec_read_unknown() -> None:
    assert [gtfs_server._wheelchair(v) for v in ("1", "2", "0", "", "3", "x", None)] == [
        1,
        2,
        0,
        0,
        0,
        0,
        0,
    ]


def test_stop_name_picks_up_the_station_and_its_platforms() -> None:
    """Typed as a name, in any case and spacing, a stop resolves like its
    station id: the station, its platforms, and the station's own spelling
    on the board."""
    table = gtfs_server._distil(_feed(), "  canal   ST ")
    assert set(table["stop_ids"]) == {"S1", "S1N"}
    assert table["stop_name"] == "Canal St"
    assert set(_arrivals(table)) == {"T1", "T2"}


def test_ids_and_names_mix_in_one_list() -> None:
    table = gtfs_server._distil(_feed(second_stop=True), "S1,Franklin St")
    assert {"S1", "S1N", "S2", "S2N"} <= set(table["stop_ids"])
    assert set(_arrivals(table)) == {"T1", "T2"}


def test_unknown_stop_name_is_still_not_found() -> None:
    with pytest.raises(gtfs_server._StopNotFound):
        gtfs_server._distil(_feed(), "Nowhere Junction")


def test_limit_option_sets_how_many_arrivals_ship(tmp_path: Path) -> None:
    """The default stays 12; "limit" lowers or raises it, capped at 60."""
    base = {"gtfs_url": "https://example.test/gtfs.zip", "stop_id": "S1"}
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        default = gtfs_server.fetch(base, {}, ctx={"data_dir": str(tmp_path)})
        one = gtfs_server.fetch({**base, "limit": 1}, {}, ctx={"data_dir": str(tmp_path)})
        huge = gtfs_server.fetch({**base, "limit": 999}, {}, ctx={"data_dir": str(tmp_path)})
    assert len(default["arrivals"]) == 2  # the whole fixture, under the default
    assert len(one["arrivals"]) == 1
    assert len(huge["arrivals"]) == 2
    assert gtfs_server.MAX_ARRIVALS == 12
    assert gtfs_server.MAX_ARRIVALS_CAP == 60


def _minimal_table(
    tz: str, times: list[list[object]], *, days: list[int] | None = None
) -> dict[str, object]:
    """Minimal distilled timetable for deterministic clock / DST tests."""
    return {
        "tz": tz,
        "stop_name": "Canal St",
        "stop_ids": ["S1N"],
        "stop_names": {"S1N": "Canal St North"},
        "stop_coords": {},
        "routes": {
            "R1": {"short": "A", "long": "Express", "type": 1, "color": "", "text_color": ""}
        },
        "services": {
            "ALL": {
                "days": days if days is not None else [1, 1, 1, 1, 1, 1, 1],
                "start": "20200101",
                "end": "20991231",
                "add": [],
                "rem": [],
            }
        },
        "trips": {f"T{i}": ["R1", "North", "0", "ALL", "S1N", 0] for i in range(1, len(times) + 1)},
        "times": times,
    }


def test_scheduled_arrival_carries_iso8601_at_with_offset_and_basis() -> None:
    """Every scheduled arrival ships an ISO 8601 ``at`` timestamp with its
    agency UTC offset, following ``time_basis`` and feeding native ``until``."""
    from app import native_convert

    paris = ZoneInfo("Europe/Paris")
    now = datetime(2026, 12, 23, 10, 33, 0, tzinfo=paris)
    # T1 arrives 10:37:00, departs 10:39:00.
    table = _minimal_table("Europe/Paris", [["T1", 10 * 3600 + 37 * 60, 1, 10 * 3600 + 39 * 60]])

    by_arr = gtfs_server._scheduled(table, now, horizon=60, walk=0, basis="arrival")
    assert len(by_arr) == 1
    assert by_arr[0]["time"] == "10:37"
    assert by_arr[0]["at"] == "2026-12-23T10:37:00+01:00"
    assert by_arr[0]["minutes"] == 4
    assert (
        native_convert.instant(by_arr[0]["at"])
        == datetime(2026, 12, 23, 10, 37, tzinfo=paris).timestamp()
    )
    assert (
        native_convert.convert(by_arr[0]["at"], {"minutes_until": True}, now=now.timestamp()) == 4
    )

    by_dep = gtfs_server._scheduled(table, now, horizon=60, walk=0, basis="departure")
    assert len(by_dep) == 1
    assert by_dep[0]["time"] == "10:39"
    assert by_dep[0]["at"] == "2026-12-23T10:39:00+01:00"
    assert by_dep[0]["minutes"] == 6


def test_after_midnight_gtfs_trip_uses_real_calendar_date_in_at() -> None:
    """GTFS times >= 24:00:00 roll ``at`` onto the real next calendar date,
    both before midnight (today's service day) and after midnight (yesterday's)."""
    paris = ZoneInfo("Europe/Paris")
    # Runs only on Wednesday 2026-12-23 (weekday index 2) at GTFS 24:30:00 -> 2026-12-24 00:30+01:00.
    wed_only = [0, 0, 1, 0, 0, 0, 0]
    table = _minimal_table("Europe/Paris", [["T1", 24 * 3600 + 30 * 60, 1]], days=wed_only)

    before_midnight = datetime(2026, 12, 23, 23, 55, 0, tzinfo=paris)
    got_before = gtfs_server._scheduled(table, before_midnight, horizon=90, walk=0)
    assert len(got_before) == 1
    assert got_before[0]["time"] == "00:30"
    assert got_before[0]["at"] == "2026-12-24T00:30:00+01:00"
    assert got_before[0]["minutes"] == 35

    after_midnight = datetime(2026, 12, 24, 0, 10, 0, tzinfo=paris)
    got_after = gtfs_server._scheduled(table, after_midnight, horizon=90, walk=0)
    assert len(got_after) == 1
    assert got_after[0]["time"] == "00:30"
    assert got_after[0]["at"] == "2026-12-24T00:30:00+01:00"
    assert got_after[0]["minutes"] == 20


def test_dst_transitions_keep_at_offset_and_elapsed_minutes_aligned() -> None:
    """Across DST spring-forward and fall-back, GTFS 'noon minus 12h' emits exact
    offsets with no nonexistent wall hour, and ``minutes`` matches ``at``."""
    from app import native_convert

    berlin = ZoneInfo("Europe/Berlin")

    # Spring-forward 2026-03-29 (02:00 jumps to 03:00):
    # GTFS 03:10:00 on 2026-03-29 (noon 12:00+02 - 12h = 22:00Z Mar 28; + 3h10m = 01:10Z = 03:10+02:00).
    # At 01:50+01:00 (00:50Z), that train is 20 real minutes away, inside a 60-minute horizon.
    now_spring = datetime(2026, 3, 29, 1, 50, 0, tzinfo=berlin)
    table_spring = _minimal_table("Europe/Berlin", [["T1", 3 * 3600 + 10 * 60, 1]])
    spring = gtfs_server._scheduled(table_spring, now_spring, horizon=60, walk=0)
    assert len(spring) == 1
    assert spring[0]["time"] == "03:10"
    assert spring[0]["at"] == "2026-03-29T03:10:00+02:00"
    assert spring[0]["minutes"] == 20
    assert (
        native_convert.convert(spring[0]["at"], {"minutes_until": True}, now=now_spring.timestamp())
        == 20
    )

    # Fall-back 2026-10-25 (02:00-02:59 repeats as +02:00 then +01:00):
    # GTFS 01:30:00 -> 02:30+02:00 (first 02:30); GTFS 02:30:00 -> 02:30+01:00 (second 02:30).
    now_fall = datetime(2026, 10, 25, 2, 10, 0, tzinfo=berlin, fold=0)
    table_fall = _minimal_table(
        "Europe/Berlin", [["T1", 1 * 3600 + 30 * 60, 1], ["T2", 2 * 3600 + 30 * 60, 1]]
    )
    fall = gtfs_server._scheduled(table_fall, now_fall, horizon=120, walk=0)
    assert [(a["trip_id"], a["at"], a["minutes"]) for a in fall] == [
        ("T1", "2026-10-25T02:30:00+02:00", 20),
        ("T2", "2026-10-25T02:30:00+01:00", 80),
    ]


def test_realtime_overlay_updates_at_and_keeps_canceled_scheduled_at() -> None:
    """Live RT predictions update ``at`` (including midnight roll-over, non-zero
    seconds, and DST elapsed minutes), while canceled and vehicle-only rows keep
    their scheduled ``time``, ``at``, and ``minutes``."""
    paris = ZoneInfo("Europe/Paris")
    now = datetime(2026, 12, 23, 23, 50, 0, tzinfo=paris)
    table = _minimal_table(
        "Europe/Paris",
        [
            ["T1", 23 * 3600 + 58 * 60, 1],
            ["T2", 23 * 3600 + 59 * 60, 1],
            ["T3", 24 * 3600 + 5 * 60, 5],
        ],
    )
    arrivals = gtfs_server._scheduled(table, now, horizon=60, walk=0)
    assert arrivals[0]["at"] == "2026-12-23T23:58:00+01:00"
    assert arrivals[1]["at"] == "2026-12-23T23:59:00+01:00"
    assert arrivals[2]["at"] == "2026-12-24T00:05:00+01:00"

    # T1 delayed past midnight to 2026-12-24 00:03:45+01:00 (non-whole minute);
    # T2 canceled; T3 has only a vehicle position report (no arrival override).
    live_epoch = int(datetime(2026, 12, 24, 0, 3, 45, tzinfo=paris).timestamp())
    live = gtfs_server._apply_realtime(
        arrivals,
        {"T1|S1N": live_epoch},
        now,
        canceled={"T2"},
        vehicles={"T3": {"seq": 1, "ts": int(now.timestamp())}},
    )
    assert live is True
    assert arrivals[0]["time"] == "00:03"
    assert arrivals[0]["at"] == "2026-12-24T00:03:45+01:00"
    assert arrivals[0]["minutes"] == 13
    assert arrivals[0]["delay"] == 6
    # Canceled row preserves its scheduled time, at, and minutes.
    assert arrivals[1]["canceled"] is True
    assert arrivals[1]["time"] == "23:59"
    assert arrivals[1]["at"] == "2026-12-23T23:59:00+01:00"
    assert arrivals[1]["minutes"] == 9
    # Vehicle-only row gets stops_away while keeping its scheduled time, at, and minutes.
    assert arrivals[2]["live"] is True
    assert arrivals[2]["stops_away"] == 4
    assert arrivals[2]["time"] == "00:05"
    assert arrivals[2]["at"] == "2026-12-24T00:05:00+01:00"
    assert arrivals[2]["minutes"] == 15

    # RT prediction across DST spring-forward, built via _scheduled so sched_epoch
    # and delay math are exercised alongside real elapsed minutes.
    berlin = ZoneInfo("Europe/Berlin")
    now_spring = datetime(2026, 3, 29, 1, 50, 0, tzinfo=berlin)
    table_spring = _minimal_table("Europe/Berlin", [["T1", 3 * 3600 + 15 * 60, 1]])
    spring_rows = gtfs_server._scheduled(table_spring, now_spring, horizon=60, walk=0)
    assert len(spring_rows) == 1
    assert spring_rows[0]["at"] == "2026-03-29T03:15:00+02:00"
    assert spring_rows[0]["minutes"] == 25

    rt_spring_epoch = int(now_spring.timestamp()) + 20 * 60
    gtfs_server._apply_realtime(spring_rows, {"T1|S1N": rt_spring_epoch}, now_spring)
    assert spring_rows[0]["time"] == "03:10"
    assert spring_rows[0]["at"] == "2026-03-29T03:10:00+02:00"
    assert spring_rows[0]["minutes"] == 20
    assert spring_rows[0]["delay"] == -5


def test_invalid_agency_timezone_falls_back_to_utc_at(tmp_path: Path) -> None:
    """An unrecognised ``agency_timezone`` falls back to UTC and still emits
    valid ISO 8601 ``at`` timestamps with a ``+00:00`` offset."""
    raw = io.BytesIO(_feed())
    rebuilt = io.BytesIO()
    with zipfile.ZipFile(raw, "r") as zin, zipfile.ZipFile(rebuilt, "w") as zout:
        for info in zin.infolist():
            if info.filename == "agency.txt":
                zout.writestr(info, "agency_id,agency_name,agency_timezone\nT,Test,Mars/Olympus\n")
            else:
                zout.writestr(info, zin.read(info.filename))

    base = {"gtfs_url": "https://example.test/bad-tz.zip", "stop_id": "S1"}
    with patch(_OPEN, return_value=_FakeResp(rebuilt.getvalue())):
        payload = gtfs_server.fetch(base, {}, ctx={"data_dir": str(tmp_path)})
    assert len(payload["arrivals"]) == 2
    for a in payload["arrivals"]:
        assert a["at"].endswith("+00:00")
        parsed = datetime.fromisoformat(a["at"])
        assert parsed.utcoffset() == timedelta(0)
        assert parsed.strftime("%H:%M") == a["time"]


def test_demo_fixtures_emit_iso8601_at() -> None:
    """Demo fixtures emit aware ISO 8601 ``at`` timestamps with offset matching ``time``."""
    from app import native_convert

    demo = gtfs_server._demo("on_time", "")
    assert demo["arrivals"]
    for a in demo["arrivals"]:
        parsed = datetime.fromisoformat(a["at"])
        assert parsed.utcoffset() is not None
        assert parsed.strftime("%H:%M") == a["time"]
        assert native_convert.instant(a["at"]) is not None


def test_widget_sample_gtfs_emits_iso8601_at() -> None:
    """The frozen dev-gallery sample for gtfs carries ISO 8601 ``at`` with offset."""
    from app import native_convert, widget_samples

    sample = widget_samples.get_sample("gtfs")
    assert sample is not None and sample["arrivals"]
    for a in sample["arrivals"]:
        parsed = datetime.fromisoformat(a["at"])
        assert parsed.utcoffset() is not None
        assert parsed.strftime("%H:%M") == a["time"]
        assert native_convert.instant(a["at"]) is not None


def test_fetch_emits_at_compatible_with_native_until(tmp_path: Path) -> None:
    """End-to-end ``fetch()`` arrivals expose ``at`` (and strip ``sched_epoch``)
    so a native scene using ``"until": "$.at"`` validates with zero warnings."""
    from app import native_convert, native_lint

    base = {"gtfs_url": "https://example.test/gtfs.zip", "stop_id": "S1"}
    with patch(_OPEN, return_value=_FakeResp(_feed())):
        payload = gtfs_server.fetch(base, {}, ctx={"data_dir": str(tmp_path)})
    assert len(payload["arrivals"]) == 2
    for a in payload["arrivals"]:
        parsed = datetime.fromisoformat(a["at"])
        assert parsed.utcoffset() is not None
        assert parsed.strftime("%H:%M") == a["time"]
        assert native_convert.instant(a["at"]) is not None
        assert "sched_epoch" not in a

    scene = {
        "scene": 0,
        "data": {"arrivals": payload["arrivals"]},
        "pages": [
            {
                "id": "transit",
                "root": {
                    "type": "each",
                    "bind": "arrivals",
                    "item": {
                        "type": "box",
                        "h": 36,
                        "children": [{"type": "text", "until": "$.at", "text": "--"}],
                    },
                },
            }
        ],
    }
    assert native_lint.scene_warnings(scene, frozenset()) == []


def test_finder_matches_all_terms_and_displays_the_stop_description(client: FlaskClient) -> None:
    src = io.BytesIO()
    with zipfile.ZipFile(src, "w") as archive:
        archive.writestr(
            "stops.txt",
            "stop_id,stop_name,stop_desc\n"
            '1333,Fullerton & Western,"Eastbound, Southwest Corner"\n'
            "18086,Fullerton & Western,Westbound\n"
            "1246,Fullerton & Albany,Eastbound\n",
        )
    with patch(_OPEN, return_value=_FakeResp(src.getvalue())):
        response = client.get(
            "/plugins/gtfs/?feed_url=https://example.test/cta.zip&q=WESTERN++fullerton"
        )
    html = response.get_data(as_text=True)
    assert "Eastbound, Southwest Corner" in html and "Westbound" in html
    assert "Albany" not in html
    assert [s["stop_id"] for s in gtfs_server._search_stops(src.getvalue(), "western east")[0]] == [
        "1333"
    ]
    assert gtfs_server._search_stops(src.getvalue(), "18086")[0][0]["stop_desc"] == "Westbound"


def test_saved_stops_round_trip_and_filter_each_departure(client: FlaskClient) -> None:
    directory = client.application.config["PLUGIN_REGISTRY"].get("gtfs").data_dir
    feed_url = "https://example.test/agency.zip?token=example-private"
    path = "/plugins/gtfs/feeds"
    created = client.post(path, data={"action": "feed", "name": "City", "gtfs_url": feed_url})
    assert created.status_code == 302 and "example-private" not in created.location
    fid = next(iter(gtfs_server._feeds(directory)))
    with patch(_OPEN, return_value=_FakeResp(_feed(second_direction="1", second_stop=True))):
        inspect = client.get(f"/plugins/gtfs/?feed={fid}&inspect=S1")
        assert b"Save stop" in inspect.data and b"example-private" not in inspect.data
    for sid, name, direction, walk in (("S1", "School", "0", 1), ("S2N", "Office", "1", 5)):
        response = client.post(
            path,
            data={
                "action": "stop",
                "feed": fid,
                "stop_id": sid,
                "name": name,
                "direction": direction,
                "walk_minutes": str(walk),
                "routes": "a" if sid == "S1" else "R1",
            },
        )
        assert response.status_code == 302
    with client.application.app_context():
        choices = gtfs_server.choices("saved_stops")
    assert "example-private" not in str(choices)
    both, school, office = [row["value"] for row in choices]
    assert both == f"{fid}/all"
    ctx = {"data_dir": str(directory)}

    def board(*keys: str) -> dict:
        return gtfs_server.fetch(
            {
                "source": "saved",
                "saved_stops": list(keys),
                "preset": "bart",
                "stop_id": "ignored",
                "walk_minutes": 90,
                "routes": "X",
                "direction": "1",
            },
            {},
            ctx=ctx,
        )

    with patch(_OPEN, side_effect=AssertionError("Expected the shared zip")):
        rows = board(both)["arrivals"]
        assert [(row["stop_name"], row["walk_minutes"]) for row in rows] == [
            ("School", 1),
            ("Office", 5),
        ]
        assert board(office)["label"] == "Office"
        assert len(board(school, office)["arrivals"]) == 2
        assert len(board(both, school)["arrivals"]) == 2
        assert "error" in board(school, "missing/other")
        assert "error" in board()
        edit = {
            "action": "stop",
            "feed": fid,
            "key": school.split("/")[1],
            "stop_id": "S1",
            "name": "Home",
        }
        for option in ({"walk_minutes": 30}, {"direction": "1"}, {"routes": "X"}):
            client.post(path, data={**edit, **option})
            assert [r["stop_name"] for r in board(both)["arrivals"]] == ["Office"]
        client.post(path, data=edit)
        assert board(school)["arrivals"][0]["stop_name"] == "Home"
        client.post(path, data={"action": "feed", "feed": fid, "name": "Renamed"})
        assert board(both)["label"] == "Renamed"
        client.post(path, data={**edit, "action": "remove_stop"})
        assert "error" in board(school)
        assert board(both)["arrivals"][0]["stop_name"] == "Office"


def test_one_trip_at_two_stops_keeps_both_platforms() -> None:
    source = _feed(second_stop=True)
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as original, zipfile.ZipFile(out, "w") as changed:
        for filename in original.namelist():
            data = original.read(filename)
            if filename == "stop_times.txt":
                data = data.replace(b"T2,", b"T1,")
            changed.writestr(filename, data)
    table = gtfs_server._distil(out.getvalue(), "S1,S2")
    rows = gtfs_server._scheduled(table, datetime.now(UTC), 90, 0)
    assert [(r["trip_id"], r["stop_id"]) for r in rows] == [("T1", "S1N"), ("T1", "S2N")]


def test_saved_feeds_require_admin_and_validate_urls(client: FlaskClient) -> None:
    directory = client.application.config["PLUGIN_REGISTRY"].get("gtfs").data_dir
    path = "/plugins/gtfs/feeds"
    client.post(path, data={"action": "feed", "name": "City", "gtfs_url": "file:///private"})
    assert not gtfs_server._feeds(directory)
    client.post(path, data={"action": "feed", "name": "City", "preset": "bart"})
    feeds = gtfs_server._feeds(directory)
    fid = next(iter(feeds))
    assert feeds[fid]["rt_url"] == gtfs_server.PRESETS["bart"]["rt_url"]
    client.application.config["TESTING"] = False
    try:
        assert client.post(path, data={"action": "remove_feed", "feed": fid}).status_code == 403
        assert client.get(f"/plugins/gtfs/?feed={fid}").status_code == 404
        assert gtfs_server._feeds(directory) == feeds
    finally:
        client.application.config["TESTING"] = True
    client.post(path, data={"action": "remove_feed", "feed": fid})
    assert not gtfs_server._feeds(directory)


def test_saved_stop_picker_passes_ids_to_canvas_without_feed_urls(client: FlaskClient) -> None:
    plugin = client.application.config["PLUGIN_REGISTRY"].get("gtfs")
    directory = plugin.data_dir
    path = "/plugins/gtfs/feeds"
    client.post(
        path,
        data={
            "action": "feed",
            "name": "City",
            "gtfs_url": "https://example.test/schedule?key=private-example",
        },
    )
    fid = next(iter(gtfs_server._feeds(directory)))
    for sid in ("S1", "S2"):
        client.post(
            path, data={"action": "stop", "feed": fid, "name": "Stop " + sid, "stop_id": sid}
        )
    keys = [row["value"] for row in gtfs_server._saved_choices(directory)][1:]
    # The hidden legacy preset dropdown must never use the network here.
    for preset in gtfs_server.PRESETS.values():
        digest = hashlib.sha1(preset["gtfs_url"].encode()).hexdigest()[:16]
        (directory / f"stops3_{digest}.json").write_text(
            json.dumps({"stops": [{"value": "a", "label": "A"}]})
        )
    options = {"source": "saved", "saved_stops": keys}
    html = client.post(
        "/pages/canvas/source-form", json={"key": "gtfs", "sid": "station", "options": options}
    )
    assert html.status_code == 200
    assert b"private-example" not in html.data
    assert len(keys) == 2 and all(key.encode() in html.data for key in keys)
    saved = client.post(
        "/pages/canvas/source-options",
        data={"key": "gtfs", "opt_source": "saved", "opt_saved_stops": keys},
    )
    assert saved.status_code == 200
    assert saved.get_json()["options"]["saved_stops"] == keys
    assert saved.get_json()["options"]["source"] == "saved"


# ----------------------------------------------------------------------
# Request headers on saved feeds
# ----------------------------------------------------------------------

_KEYED = {
    "gtfs_url": "https://api.example.test/schedule",
    "rt_url": "https://api.example.test/trips",
    "alerts_url": "https://api.example.test/alerts",
    "vehicles_url": "https://api.example.test/vehicles",
}
_HEADERS = '{"Authorization": "apikey private-example"}'


def _gtfs_dir(client: FlaskClient) -> Path:
    directory: Path = client.application.config["PLUGIN_REGISTRY"].get("gtfs").data_dir
    return directory


def _save_feed(client: FlaskClient, **fields: str) -> None:
    data = {"action": "feed", "name": "City", **fields}
    assert client.post("/plugins/gtfs/feeds", data=data).status_code == 302


def _keyed_board(client: FlaskClient, **fields: str) -> tuple[str, dict[str, object]]:
    """Save a feed with one stop, and return its id and the cell options for it."""
    _save_feed(client, **{**_KEYED, **fields})
    fid = next(iter(gtfs_server._feeds(_gtfs_dir(client))))
    client.post(
        "/plugins/gtfs/feeds", data={"action": "stop", "feed": fid, "name": "Home", "stop_id": "S1"}
    )
    return fid, {"source": "saved", "saved_stops": [f"{fid}/all"]}


def _serve(seen: dict[str, str | None]) -> object:
    def opener(self: object, req: urllib.request.Request, **_: object) -> _FakeResp:
        seen[req.full_url] = req.get_header("Authorization")
        return _FakeResp(_feed() if req.full_url.endswith("schedule") else b"")

    return opener


@pytest.mark.parametrize(
    ("headers", "expected"), [(_HEADERS, "apikey private-example"), ("", None)]
)
def test_saved_headers_reach_every_feed(
    client: FlaskClient, headers: str, expected: str | None
) -> None:
    _, options = _keyed_board(client, headers=headers)
    seen: dict[str, str | None] = {}
    with patch(_OPEN, _serve(seen)):
        board = gtfs_server.fetch(options, {}, ctx={"data_dir": str(_gtfs_dir(client))})
    assert board["arrivals"]
    assert seen == dict.fromkeys(_KEYED.values(), expected)


def test_stop_finder_sends_the_saved_headers(client: FlaskClient) -> None:
    fid, _ = _keyed_board(client, headers=_HEADERS)
    seen: dict[str, str | None] = {}
    with patch(_OPEN, _serve(seen)):
        page = client.get(f"/plugins/gtfs/?feed={fid}&q=canal")
    assert b"Canal St" in page.data
    assert seen == {_KEYED["gtfs_url"]: "apikey private-example"}


def test_headers_in_a_cell_are_ignored(tmp_path: Path) -> None:
    """Only a saved feed has headers, so a page never needs to hold a key."""
    seen: dict[str, str | None] = {}
    options = {**_KEYED, "stop_id": "S1", "headers": {"Authorization": "x"}}
    with patch(_OPEN, _serve(seen)):
        gtfs_server.fetch(options, {}, ctx={"data_dir": str(tmp_path)})
    assert seen == dict.fromkeys(_KEYED.values(), None)


def test_headers_are_not_repeated_to_a_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("no_proxy", "*")
    seen: list[tuple[str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(302 if self.path == "/start" else 200)
            if self.path == "/start":
                port = self.server.server_address[1]
                self.send_header("Location", f"http://localhost:{port}/moved")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/start"
        try:
            gtfs_server._download(url, 5, {"Authorization": "apikey k"})
        finally:
            server.shutdown()
    assert seen == [("/start", "apikey k"), ("/moved", None)]


def test_headers_are_kept_replaced_and_removed_without_being_shown(client: FlaskClient) -> None:
    directory = _gtfs_dir(client)
    fid, _ = _keyed_board(client, headers=_HEADERS)

    def saved() -> object:
        return gtfs_server._feeds(directory)[fid].get("headers")

    page = client.get(f"/plugins/gtfs/?feed={fid}")
    assert b"Remove request headers" in page.data
    assert b"private-example" not in page.data
    with client.application.app_context():
        assert "private-example" not in str(gtfs_server.choices("saved_stops"))
    _save_feed(client, feed=fid, name="Renamed")
    assert saved() == {"Authorization": "apikey private-example"}
    _save_feed(client, feed=fid, headers='{"X-Key": "new"}')
    assert saved() == {"X-Key": "new"}
    _save_feed(client, feed=fid, clear_headers="on")
    assert saved() is None
    _save_feed(client, feed=fid, headers=_HEADERS)
    _save_feed(client, feed=fid, preset="bart")
    assert saved() is None


def test_headers_do_not_follow_a_feed_to_a_new_server(client: FlaskClient) -> None:
    directory = _gtfs_dir(client)
    fid, _ = _keyed_board(client, headers=_HEADERS)
    before = gtfs_server._feeds(directory)[fid]
    elsewhere = "https://other.example.test/trips"
    _save_feed(client, feed=fid, rt_url=elsewhere)
    assert gtfs_server._feeds(directory)[fid] == before
    assert b"Enter the request headers again" in client.get("/plugins/gtfs/").data
    # A new path on the same server is fine, and so is typing the key again.
    _save_feed(client, feed=fid, rt_url="https://api.example.test/v2/trips")
    assert gtfs_server._feeds(directory)[fid]["headers"] == before["headers"]
    _save_feed(client, feed=fid, rt_url=elsewhere, headers=_HEADERS)
    assert gtfs_server._feeds(directory)[fid]["rt_url"] == elsewhere


@pytest.mark.parametrize(
    "headers", ["apikey private-example", "[1]", '{"Host": "x"}', '{"A": "b\\r\\nC: d"}']
)
def test_unusable_headers_are_refused(client: FlaskClient, headers: str) -> None:
    _save_feed(client, **_KEYED, headers=headers)
    assert not gtfs_server._feeds(_gtfs_dir(client))
    page = client.get("/plugins/gtfs/").data
    assert b"Check the request headers" in page and b"private-example" not in page


def test_refused_feed_says_so_and_new_headers_retry_at_once(client: FlaskClient) -> None:
    fid, options = _keyed_board(client, headers=_HEADERS)
    ctx = {"data_dir": str(_gtfs_dir(client))}
    refusal = urllib.error.HTTPError(_KEYED["gtfs_url"], 401, "no", Message(), None)
    with patch(_OPEN, side_effect=refusal):
        error = gtfs_server.fetch(options, {}, ctx=ctx)["error"]
        page = client.get(f"/plugins/gtfs/?feed={fid}&q=canal").data
    assert "HTTP 401" in error and "private-example" not in error
    assert b"HTTP 401" in page
    _save_feed(client, feed=fid, headers='{"Authorization": "apikey fixed"}')
    with patch(_OPEN, _serve({})):
        assert gtfs_server.fetch(options, {}, ctx=ctx)["arrivals"]


@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"headers": "apikey private-example"}, "headers"),
        ({"rt_url": "not a url"}, "rt_url"),
        ({"gtfs_url": ""}, "gtfs_url"),
        ({"name": "city"}, "name"),
    ],
)
def test_scripted_form_names_the_input_to_fix(
    client: FlaskClient, fields: dict[str, str], field: str
) -> None:
    """The page shows the error on that input and keeps everything typed."""
    _save_feed(client, **_KEYED)
    before = gtfs_server._feeds(_gtfs_dir(client))
    reply = client.post(
        "/plugins/gtfs/feeds",
        data={"action": "feed", "name": "Other", **_KEYED, **fields},
        headers={"Accept": "application/json"},
    )
    assert reply.status_code == 422
    assert reply.get_json()["field"] == field and reply.get_json()["error"]
    assert "private-example" not in reply.get_data(as_text=True)
    assert gtfs_server._feeds(_gtfs_dir(client)) == before
    # No message is left behind to appear on the next page.
    assert reply.get_json()["error"] not in client.get("/plugins/gtfs/").get_data(as_text=True)


def test_scripted_form_is_told_where_to_go_next(client: FlaskClient) -> None:
    reply = client.post(
        "/plugins/gtfs/feeds",
        data={"action": "feed", "name": "City", **_KEYED},
        headers={"Accept": "application/json"},
    )
    fid = next(iter(gtfs_server._feeds(_gtfs_dir(client))))
    assert reply.get_json() == {"location": f"/plugins/gtfs/?feed={fid}"}
