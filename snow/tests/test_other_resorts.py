from datetime import datetime, timezone

import pytest

from snow_report import big_sky, grand_targhee, jackson_hole

# --- Big Sky: trimmed from the snow depth page and the webcams page ---

STATION_PANEL = """<section role="tabpanel" id="panel_{key}" aria-labelledby="tab_{key}" tabindex="0">{offline}
<div class="pb-6 pt-8 grid">
<div class="align-top"><div class="text-4xl font-semibold block align-top text-black">{new}<span class="text-4xl">&quot;</span></div><div class="text-sm font-normal block text-black">New Snow<br />4 p.m. to Now</div></div>
<div class="align-top"><div class="text-4xl font-semibold block align-top text-black">{day}<span class="text-4xl">&quot;</span></div><div class="text-sm font-normal block text-black">Last 24 Hours</div></div>
<div class="align-top"><div class="text-4xl font-semibold block align-top text-black">{week}<span class="text-4xl">&quot;</span></div><div class="text-sm font-normal block text-black">Last 7 Days</div></div>
<div class="align-top"><div class="text-4xl font-semibold block align-top text-black">{base}<span class="text-4xl">&quot;</span></div><div class="text-sm font-normal block text-black">Base Depth</div></div>
</div></section>"""
SNOW_PAGE = (
    '<button role="tab" id="tab_andesite" data-stationname="andesite"><span class="text-black">Andesite</span></button>'
    '<button role="tab" id="tab_libertybowl"><span class="text-bsr-blue">Liberty Bowl</span></button>'
    '<button role="tab" id="tab_lookoutridge"><span class="text-bsr-blue">Lookout Ridge</span></button>'
    + STATION_PANEL.format(key="andesite", offline="", new=6, day=6, week=6, base=8)
    + STATION_PANEL.format(key="libertybowl", offline="<p>This station is offline.</p>", new="--", day="--", week="--", base="--")
    + STATION_PANEL.format(key="lookoutridge", offline="", new=9, day=9, week=9, base=17)
)
WEBCAMS_PAGE = (
    '<iframe class="aspect-video" src="https://camstreamer.com/embed/abc?enablejsapi=1&amp;rel=0" loading="lazy" title="Lone Peak Tram Camera"></iframe>'
    '<iframe src="https://camstreamer.com/embed/abc?enablejsapi=1&amp;rel=0" title="Lone Peak Tram Camera"></iframe>'  # repeated in the page
    '<iframe src="https://camstreamer.com/embed/def" title="Everett&#x27;s 8800 Camera"></iframe>'
    '<iframe src="https://www.youtube.com/embed/xyz" title="Promo video"></iframe>'
)
NOW = datetime(2026, 11, 18, 19, 0, tzinfo=timezone.utc)


def test_big_sky_parses_each_station() -> None:
    andesite, liberty, lookout = big_sky.parse_snow(SNOW_PAGE)
    assert andesite == {
        "name": "Andesite", "offline": False, "Since 4 p.m.": '6"', "Last 24 hours": '6"',
        "Last 2 days": None, "Last 3 days": None, "Last 7 days": '6"', "Base depth": '8"',
    }
    assert (liberty["name"], liberty["offline"]) == ("Liberty Bowl", True)
    assert lookout["Base depth"] == '17"'


def test_big_sky_webcams_are_deduplicated_live_players() -> None:
    cams = big_sky.parse_webcams(WEBCAMS_PAGE)
    assert [(c.name, c.kind, c.src) for c in cams] == [
        ("Lone Peak Tram", "embed", "https://camstreamer.com/embed/abc?enablejsapi=1&rel=0"),
        ("Everett's 8800", "embed", "https://camstreamer.com/embed/def"),
    ]


def test_big_sky_summary_spans_online_stations() -> None:
    resort = big_sky.build(big_sky.parse_snow(SNOW_PAGE), big_sky.parse_webcams(WEBCAMS_PAGE), NOW)
    assert [(s.label, s.value) for s in resort.summary] == [
        ("Last 24 hours", "6–9″"), ("Last 7 days", "6–9″"), ("Snow depth", "8–17″"), ("Season total", "–"),
    ]
    assert resort.tables[0].rows[1] == ["Liberty Bowl", "Offline", "–", "–", "–", "–", "–"]
    assert resort.featured_webcam == 0


# --- Jackson Hole: trimmed Bridger-Teton Avalanche Center station rows ---

def btac(sid, **values):
    return {"station_id": sid, "created_at": "2026-12-16 05:05:10.760247-07", **values}


JH_TODAY = [
    btac("1", curtemp="4", maxtemp="18", mintemp="4", avewindspd="25", avewinddir="290", maxgust="58"),
    btac("2", curtemp="6", maxtemp="22", mintemp="6", newsnow="4.0", swe="0.35", density="8.8", depth="47", ttlsnowfall="116"),
    btac("5", newsnow="2.0", depth="38", ttlsnowfall="84"),
    btac("13", newsnow="9.0"),  # another range's station, not shown
]


def jh_days(*new_snow):
    """Today's rows, then one morning per earlier day with Rendezvous Bowl's new snow."""
    return [JH_TODAY, *([btac("2", newsnow=n)] for n in new_snow)]


def test_jackson_hole_from_bridger_teton_stations() -> None:
    resort = jackson_hole.build(jh_days("1", "0", "3.5", "0", "0", "2"))
    assert [(s.label, s.value, s.detail) for s in resort.summary] == [
        ("Last 24 hours", "4″", "Rendezvous Bowl"), ("Last 7 days", "10.5″", "Rendezvous Bowl"),
        ("Snow depth", "47″", "Rendezvous Bowl"), ("Season total", "116″", "Rendezvous Bowl"),
    ]
    snow, weather = resort.tables
    assert snow.rows == [
        ["Rendezvous Bowl (9,580 ft)", "4″", "10.5″", "0.35″", "8.8%", "47″", "116″"],
        ["Mid-mountain (8,180 ft)", "2″", "–", "–", "–", "38″", "84″"],  # no earlier mornings for it
    ]
    assert weather.rows[0] == ["Summit (10,450 ft)", "4°F", "18°F", "4°F", "25 mph", "W (290°)", "58 mph"]
    assert [row[0] for row in weather.rows] == ["Summit (10,450 ft)", "Rendezvous Bowl (9,580 ft)", "Mid-mountain (8,180 ft)"]
    assert resort.webcams == [] and resort.featured_webcam is None  # Jackson Hole's webcams aren't used
    assert resort.source == "Bridger-Teton Avalanche Center"
    assert resort.updated == "2026-12-16T05:05:10-07:00"


def test_jackson_hole_week_needs_every_morning() -> None:
    resort = jackson_hole.build(jh_days("1", "0", "3.5"))  # only 4 mornings
    assert resort.summary[1].value == "–"
    with pytest.raises(RuntimeError, match="No Bridger-Teton"):
        jackson_hole.build([[]])


def test_jackson_hole_fetches_past_mornings_once() -> None:
    import asyncio
    from datetime import date

    import httpx

    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        day = request.url.params["day"]
        asked.append(day)
        if day == "2026-12-16":
            return httpx.Response(200, json={"data": []})  # not posted yet this morning
        return httpx.Response(200, json={"data": JH_TODAY if day == "2026-12-15" else [btac("2", newsnow="1")]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            jackson_hole._past.clear()
            first = await jackson_hole.fetch(client, date(2026, 12, 16))
            count = len(asked)
            await jackson_hole.fetch(client, date(2026, 12, 16))
            return first, count

    first, count = asyncio.run(run())
    assert first.summary[1].value == "10″"  # 4 + six mornings of 1
    assert count == 8 and len(asked) == 10  # the second fetch asks only for the latest mornings again


# --- Grand Targhee: trimmed SNOTEL response ---

def snotel(code: str, values: list[tuple[str, float]]) -> dict:
    return {"stationElement": {"elementCode": code}, "values": [{"date": d, "value": v} for d, v in values]}


SNOTEL = [{"stationTriplet": "1082:WY:SNTL", "data": [
    snotel("SNWD", [("2026-11-11 10:00", 6), ("2026-11-16 10:00", 7), ("2026-11-17 10:00", 8), ("2026-11-18 10:00", 14)]),
    snotel("WTEQ", [("2026-11-17 10:00", 1.9), ("2026-11-18 10:00", 2.6)]),
    snotel("TOBS", [("2026-11-18 10:00", 14.0)]),
]}]


def test_grand_targhee_depth_and_changes() -> None:
    resort = grand_targhee.build(SNOTEL)
    assert [(s.label, s.value) for s in resort.summary] == [
        ("Last 24 hours", "6″"), ("Last 7 days", "8″"), ("Snow depth", "14″"), ("Season total", "–"),
    ]
    current, changes = resort.tables
    assert current.rows[-1] == ["Reading", "Nov 18, 11:00 AM MST"]  # 10:00 PST
    assert changes.rows == [
        ["Last 24 hours", "+6″", "+0.7″"],
        ["Last 48 hours", "+7″", "–"],  # no water reading that far back
        ["Last 7 days", "+8″", "–"],
    ]
    assert resort.webcams == [] and resort.webcams_page


def test_grand_targhee_needs_depth_readings() -> None:
    with pytest.raises(RuntimeError, match="No snow depth"):
        grand_targhee.build([{"data": []}])
