"""HLS-окно: разбор плейлиста с байтовыми диапазонами и выбор дорожек."""

from __future__ import annotations

from mediafetch import hls as H

PLAYLIST = """#EXTM3U
#EXT-X-VERSION:6
#EXT-X-TARGETDURATION:4
#EXT-X-PLAYLIST-TYPE:VOD
#EXT-X-MAP:URI="https://cdn.example/v.mp4",BYTERANGE="807@0"
#EXTINF:4,
#EXT-X-BYTERANGE:419027@807
https://cdn.example/v.mp4?kcd=AAA
#EXTINF:4,
#EXT-X-BYTERANGE:475335@419834
https://cdn.example/v.mp4?kcd=AAA
#EXTINF:4.5,
#EXT-X-BYTERANGE:500000@895169
https://cdn.example/v.mp4?kcd=AAA
#EXT-X-ENDLIST
"""


def test_parse_playlist_byteranges() -> None:
    init, segs = H.parse_playlist(PLAYLIST)
    assert init == {"uri": "https://cdn.example/v.mp4", "len": 807, "off": 0}
    assert [s["t"] for s in segs] == [0.0, 4.0, 8.0]
    assert [s["dur"] for s in segs] == [4.0, 4.0, 4.5]
    assert segs[0]["off"] == 807 and segs[0]["len"] == 419027
    assert segs[2]["off"] == 895169 and segs[2]["len"] == 500000
    assert segs[1]["uri"].endswith("kcd=AAA")


def test_parse_playlist_plain_segments_not_supported() -> None:
    plain = "#EXTM3U\n#EXTINF:4,\nhttps://cdn.example/a.ts\n#EXTINF:4,\nhttps://cdn.example/b.ts\n"
    init, segs = H.parse_playlist(plain)
    assert init is None and segs == []


def test_pick_tracks() -> None:
    formats = [
        {"format_id": "a", "vcodec": "none", "acodec": None, "height": None},
        {"format_id": "360", "vcodec": "avc1", "height": 360},
        {"format_id": "720", "vcodec": "avc1", "height": 720},
        {"format_id": "1080", "vcodec": "avc1", "height": 1080},
    ]
    video, audio = H._pick(formats, 720)
    assert video is not None and audio is not None
    assert video["format_id"] == "720"
    assert audio["format_id"] == "a"
    small, _ = H._pick(formats, 480)
    assert small is not None and small["format_id"] == "360"


def test_ranges_grouped_by_uri() -> None:
    segs = [
        {"t": 0.0, "dur": 4.0, "len": 100, "off": 806, "uri": "https://cdn/a.mp4"},
        {"t": 4.0, "dur": 4.0, "len": 200, "off": 906, "uri": "https://cdn/a.mp4"},
        {"t": 8.0, "dur": 4.0, "len": 300, "off": 0, "uri": "https://cdn/b.mp4"},
        {"t": 12.0, "dur": 4.0, "len": 400, "off": 300, "uri": "https://cdn/b.mp4"},
    ]
    assert H._ranges_for(segs) == [
        ("https://cdn/a.mp4", 806, 1105),
        ("https://cdn/b.mp4", 0, 699),
    ]


def test_range_resumes_after_break(tmp_path, monkeypatch) -> None:
    calls: list[tuple[int, int]] = []

    def fake_run(args, cfg, on_bytes, dest, timeout=900):
        first, last = (int(x) for x in args[args.index("-r") + 1].split("-"))
        calls.append((first, last))
        size = last - first + 1
        if len(calls) == 1:
            # первый заход оборвался на половине — полукачанный кусок должен остаться
            dest.write_bytes(b"z" * (size // 2))
            raise RuntimeError("curl: (18) transfer closed with bytes remaining")
        dest.write_bytes(b"z" * size)
        on_bytes(size)

    monkeypatch.setattr(H, "_run_curl", fake_run)
    monkeypatch.setattr(H.time, "sleep", lambda *_: None)
    path = tmp_path / "body"
    H._range(path, object(), "https://cdn/x.mp4", 100, 109, "UA", "ref",
             on_bytes=lambda n: None)
    assert [first for first, _ in calls] == [100, 105]
    assert path.stat().st_size == 10
