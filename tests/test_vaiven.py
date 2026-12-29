"""Pruebas sin red ni cuentas reales.  Ejecutar: python -m pytest -q"""
import os
import tempfile
import time

os.environ["VAIVEN_DATA"] = tempfile.mkdtemp(prefix="vaiven-test-")

import pytest
from mutagen.mp3 import MP3
from fastapi.testclient import TestClient

from backend import backups, downloader, library, links, matching, migrator, sources, spotify_service, ytmusic_service
from backend.errors import AppError, friendly
from backend.main import app

BASE = "http://127.0.0.1:8765"


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url=BASE) as c:
        yield c


def song(title, artist="Queen", duration=200, **extra):
    return {"title": title, "artists": [artist], "album": "Álbum", "album_artist": artist, "year": "1975", "track_number": 1,
            "disc_number": 1, "duration": duration, "isrc": None, "cover": None, "spotify_id": None, "video_id": None, **extra}


def cand(title, artist="Queen", duration=200, id="aaaaaaaaaaa"):
    return {"id": id, "title": title, "artists": [artist], "album": "", "duration": duration, "cover": None, "url": ""}


def wait(client, jid):
    for _ in range(200):
        job = client.get(f"/api/jobs/{jid}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError("la tarea no terminó")


# ---------------------------------------------------------------- emparejamiento
@pytest.mark.parametrize("a, b, same", [
    (song("Bohemian Rhapsody - Remastered 2011", duration=354), cand("Bohemian Rhapsody", duration=355), True),
    (song("Corazón Espinado (feat. Maná)", "Santana", 275), cand("Corazon Espinado", "Santana", 276), True),
    (song("Under Pressure"), cand("Under Pressure (Live)", duration=230), False),
    (song("Under Pressure"), cand("Under Pressure (Karaoke Version)", "Sing King", 201), False),
    (song("Halo", "Beyoncé", 261), cand("Halo", "Starset", 255), False),
    (song("夜に駆ける", "YOASOBI", 261), cand("夜に駆ける", "YOASOBI", 262), True),
    (song("Thunderstruck", "AC/DC", 292), cand("AC/DC - Thunderstruck (Official Video)", "acdcVEVO", 293), True),
    (song("One", "Metallica", 446), cand("One", "U2", 276), False),
    (song("Intro (Parte 2)", "X Y", 60), cand("Intro (Parte 1)", "X Y", 190), False),
])
def test_match(a, b, same):
    assert (matching.score(a, b) >= matching.THRESHOLD) is same, matching.score(a, b)


# ---------------------------------------------------------------- copias
def test_backup_roundtrip():
    for export, name in ((backups.export_json, "x.json"), (backups.export_csv, "x.csv")):
        backups.import_file(name, export([{"name": "Señales, y «más»", "tracks": [song("Ñandú", "A, B", isrc="US1")]}]))
        ref = backups.playlists()[0]["ref"].removeprefix("backup:")
        p = backups.playlist(ref)
        assert p["name"] == "Señales, y «más»" and p["tracks"][0]["title"] == "Ñandú" and p["tracks"][0]["duration"] == 200


def test_exportify_csv():
    csv = ('"Track URI","Track Name","Album Name","Artist Name(s)","Track Duration (ms)"\n'
           '"spotify:track:4u7EnebtmKWzUH433cf5Qv","Tema","Disco","Uno,Dos","354320"\n')
    assert backups.import_file("mi_lista.csv", csv.encode()) == 1
    p = backups.playlist(backups.playlists()[0]["ref"].removeprefix("backup:"))
    t = p["tracks"][0]
    assert (p["name"], t["artists"], t["duration"], t["spotify_id"]) == ("mi lista", ["Uno", "Dos"], 354, "4u7EnebtmKWzUH433cf5Qv")


@pytest.mark.parametrize("name, body", [("a.json", b"{roto"), ("a.csv", b"foo,bar\n1,2\n"), ("a.json", b'{"playlists": []}'), ("a.csv", b"")])
def test_bad_backup(name, body):
    with pytest.raises(AppError):
        backups.import_file(name, body)


# ---------------------------------------------------------------- cabeceras y enlaces
COOKIE = "SID=1; __Secure-3PAPISID=abc/def; x=y"


@pytest.mark.parametrize("raw", [
    f"accept: */*\nx-goog-authuser: 1\ncookie: {COOKIE}\n",
    f"accept\n*/*\nx-goog-authuser\n1\ncookie\n{COOKIE}",
    f"accept:\n*/*\nx-goog-authuser:\n1\ncookie:\n{COOKIE}",
    f'{{"Accept": "*/*", "X-Goog-AuthUser": "1", "Cookie": "{COOKIE}"}}',
    f'fetch("https://music.youtube.com/youtubei/v1/browse", {{"headers": {{"x-goog-authuser": "1", "cookie": "{COOKIE}"}}, "method": "POST"}});',
])
def test_headers(raw):
    h = ytmusic_service.parse_headers(raw)
    assert h["cookie"] == COOKIE and h["x-goog-authuser"] == "1" and "SAPISIDHASH" in h["authorization"]


def test_headers_without_session():
    with pytest.raises(AppError):
        ytmusic_service.parse_headers("cookie: SID=1")


def test_links(monkeypatch):
    for mod, names in ((spotify_service, ("track", "album", "playlist")), (ytmusic_service, ("track", "playlist"))):
        for n in names:
            monkeypatch.setattr(mod, n, lambda i, n=n, m=mod.__name__[-15:], **k: (n, i))
    go = sources.load_link
    assert go("https://open.spotify.com/intl-es/track/4u7EnebtmKWzUH433cf5Qv?si=1") == ("track", "4u7EnebtmKWzUH433cf5Qv")
    assert go("spotify:album:6i6folBtxKV28WX3msQ4FE") == ("album", "6i6folBtxKV28WX3msQ4FE")
    assert go("https://music.youtube.com/watch?v=NPdgPZ0u3zQ&list=RDAMVM1") == ("track", "NPdgPZ0u3zQ")
    assert go("music.youtube.com/playlist?list=OLAK5uy_x-1") == ("playlist", "OLAK5uy_x-1")
    assert go("https://youtu.be/NPdgPZ0u3zQ?t=3") == ("track", "NPdgPZ0u3zQ")
    for bad in ("hola", "https://evil.com/track/abc", "https://open.spotify.com/artist/abc", ""):
        with pytest.raises(AppError):
            go(bad)


# ---------------------------------------------------------------- respuestas de Spotify (formato 2026)
def test_spotify_playlist_new_format(monkeypatch):
    def t(n):
        return {"item": {"type": "track", "name": f"T{n}", "id": f"{n:022d}", "artists": [{"name": "A"}], "duration_ms": 1000,
                         "album": {"name": "D", "release_date": "1999-01-01", "images": []}, "external_ids": {"isrc": "X"}}}

    class SP:
        def playlist(self, pid, fields): return {"name": "L", "images": None}
        def playlist_items(self, pid, limit, offset, additional_types):
            rows = [t(n) for n in range(120)][offset:offset + limit]
            return {"items": rows + [{"item": None}, None], "next": "x" if offset + limit < 120 else None}
    monkeypatch.setattr(spotify_service, "_call", lambda fn, user=True: fn(SP()))
    p = spotify_service.playlist("abc")
    assert len(p["tracks"]) == 120 and p["tracks"][0]["year"] == "1999" and p["tracks"][119]["title"] == "T119"


# ---------------------------------------------------------------- migración completa con un YouTube Music simulado
class FakeYTM:
    def __init__(self): self.lists, self.names, self.searches, self.fail_add = {}, {}, 0, False
    def connected(self): return True
    def candidates(self, t, kind="songs"):
        self.searches += 1
        if t["title"].startswith("Rara"): return [cand("Otra cosa", "Nadie", 90, "zzzzzzzzzzz")]
        if t["title"] == "Rota": raise RuntimeError("fallo puntual")
        return [cand(t["title"], t["artists"][0], t["duration"], f"id-{t['title']:0>8}")]
    def check_session(self): pass
    def playlists(self): return [{"ref": f"ytm:{pid}", "name": n} for n, pid in self.names.items()]
    def find_playlist(self, name, skip=frozenset()): return None if self.names.get(name) in skip else self.names.get(name)
    def ids_if_exists(self, pid): return self.existing_ids(pid) if pid in self.lists else None
    def create_playlist(self, name, d): self.names[name] = f"PL{len(self.lists)}"; self.lists[self.names[name]] = []; return self.names[name]
    def existing_ids(self, pid): return list(self.lists[pid])
    def add_items(self, pid, ids):
        if self.fail_add: raise RuntimeError("no se pudo")
        self.lists[pid] += ids
    def playlist_url(self, pid): return f"https://x/{pid}"


@pytest.fixture
def fake(monkeypatch):
    f = FakeYTM()
    monkeypatch.setitem(migrator.SERVICES, "ytm", f)
    monkeypatch.setattr(matching, "_cache", {})
    monkeypatch.setattr(links, "_links", {})
    lists = {"spotify:a": [song(f"C{i}") for i in range(60)] + [song("Rara 1"), song("Rota")], "spotify:b": [song("C1")]}

    def load(ref):
        if ref == "spotify:x": raise AppError("Lista privada")
        return {"name": f"Lista {ref[-1]}", "description": "", "tracks": lists[ref]}
    monkeypatch.setattr(sources, "load", load)
    return f


def test_migration(client, fake):
    body = {"refs": ["spotify:a", "spotify:x", "spotify:b"], "target": "ytm"}
    job = wait(client, client.post("/api/migrate", json=body).json()["id"])
    assert job["status"] == "done", job["error"]
    assert job["counts"]["ok"] == 61 and job["counts"]["missing"] == 1 and job["counts"]["error"] == 1
    assert job["playlists"][1]["error"] == "Lista privada" and job["progress"] == 100
    assert fake.lists["PL0"] == [f"id-{f'C{i}':0>8}" for i in range(60)]  # mismo orden que el original

    # Repetir no duplica nada
    again = wait(client, client.post("/api/migrate", json={**body, "refs": ["spotify:a"]}).json()["id"])
    assert again["counts"]["skipped"] == 60 and len(fake.lists["PL0"]) == 60

    # Elegir a mano y reintentar
    miss = next(e for e in job["entries"] if e["status"] == "missing")
    assert miss["candidates"][0]["id"] == "zzzzzzzzzzz"
    r = client.post(f"/api/jobs/{job['id']}/resolve", json={"entry": miss["i"], "id": "zzzzzzzzzzz", "title": "Otra cosa"})
    assert r.status_code == 200 and fake.lists["PL0"][-1] == "zzzzzzzzzzz"
    fake.candidates = lambda t, kind="songs": [cand(t["title"], id="ya-aparecio")]
    client.post(f"/api/jobs/{job['id']}/retry")
    job = wait(client, job["id"])
    assert job["counts"]["ok"] == 63 and fake.lists["PL0"][-1] == "ya-aparecio"
    assert "Transferida" in client.get(f"/api/jobs/{job['id']}/report.csv").text


def copied(client):
    return client.get("/api/copied?source=spotify&target=ytm").json()["copies"]


def test_resume_after_cut(client, fake):
    """La sesión se cae a la mitad: al repetir solo se mueve lo que faltaba, en la misma playlist."""
    body, real, calls = {"refs": ["spotify:a"], "target": "ytm", "counts": {"spotify:a": 62}}, fake.add_items, []

    def cut(pid, ids):
        calls.append(ids)
        if len(calls) == 3: raise AppError("Tu sesión caducó.", 401)
        real(pid, ids)
    fake.add_items = cut
    job = wait(client, client.post("/api/migrate", json=body).json()["id"])
    assert job["status"] == "error" and len(fake.lists["PL0"]) == 24
    assert (copied(client)["spotify:a"]["done"], copied(client)["spotify:a"]["total"]) == (24, 62)
    marks = [t["copied"] for t in client.get("/api/tracks?ref=spotify:a&target=ytm").json()["tracks"]]
    assert marks == [True] * 24 + [False] * 38

    # Aunque la hayas renombrado allá, no se clona ni se vuelve a buscar lo que ya pasó
    fake.add_items, fake.names, fake.searches = real, {"Otro nombre": "PL0"}, 0
    job = wait(client, client.post("/api/migrate", json=body).json()["id"])
    assert job["counts"]["skipped"] == 24 and job["counts"]["ok"] == 36
    assert list(fake.lists) == ["PL0"] and len(fake.lists["PL0"]) == len(set(fake.lists["PL0"])) == 60
    assert copied(client)["spotify:a"]["done"] == 60 and fake.searches < 45


def test_swapped_ids_are_not_repeated(client, fake):
    """YouTube a veces guarda otra versión con distinto ID: no cuenta como faltante."""
    body = {"refs": ["spotify:b"], "target": "ytm"}
    wait(client, client.post("/api/migrate", json=body).json()["id"])
    fake.lists["PL0"] = ["otro-id"]
    wait(client, client.post("/api/migrate", json=body).json()["id"])
    assert fake.lists["PL0"] == ["otro-id"]


def test_two_songs_same_video(client, fake, monkeypatch):
    """Dos versiones del original dan el mismo video: el destino tiene menos canciones y no por eso se repite nada."""
    tracks = [song(f"C{i}") for i in range(5)] + [song("C1", duration=209), song("Rara 9")]
    monkeypatch.setattr(sources, "load", lambda ref: {"name": "Doble", "description": "", "tracks": tracks})
    body = {"refs": ["spotify:z"], "target": "ytm"}
    first = wait(client, client.post("/api/migrate", json=body).json()["id"])
    assert len(fake.lists["PL0"]) == 5 and first["counts"]["missing"] == 1 and copied(client)["spotify:z"]["done"] == 6
    fake.lists["PL0"][0], fake.searches = "otro-id", 0  # y YouTube guardó una con otro ID
    again = wait(client, client.post("/api/migrate", json=body).json()["id"])
    assert len(fake.lists["PL0"]) == 5 and again["counts"]["skipped"] == 6 and fake.searches == 2  # solo buscó la que falta
    assert again["progress"] == 100


def test_deleted_destination_starts_over(client, fake, monkeypatch):
    body = {"refs": ["spotify:b"], "target": "ytm"}
    wait(client, client.post("/api/migrate", json=body).json()["id"])
    fake.lists.clear(); fake.names.clear()
    links._links["ytm|spotify:b"]["at"] = 0
    assert copied(client) == {}
    job = wait(client, client.post("/api/migrate", json=body).json()["id"])
    assert job["counts"]["ok"] == 1 and sum(map(len, fake.lists.values())) == 1


def test_same_name_is_not_mixed(client, fake, monkeypatch):
    monkeypatch.setattr(sources, "load", lambda ref: {"name": "Mix", "description": "", "tracks": [song(f"De {ref}")]})
    fake.create_playlist = lambda n, d: (fake.names.__setitem__(n, f"PL{len(fake.lists)}"), fake.lists.__setitem__(fake.names[n], []), fake.names[n])[2]
    wait(client, client.post("/api/migrate", json={"refs": ["spotify:p", "spotify:q"], "target": "ytm"}).json()["id"])
    assert [len(v) for v in fake.lists.values()] == [1, 1]


def test_history_seeds_memory(monkeypatch, tmp_path):
    from types import SimpleNamespace as N
    monkeypatch.setattr(links, "_links", {})
    monkeypatch.setattr(links, "FILE", tmp_path / "copias.json")
    entry = lambda t, st: {"playlist": 0, "track": song(t), "status": st}
    links.seed([N(kind="migrate", created=1, params={"target": "ytm"}, playlists=[{"ref": "spotify:a", "dest_id": "PL9", "url": "u"}],
                  entries=[entry("A", "ok"), entry("B", "skipped"), entry("C", "missing")]), N(kind="download", created=2)])
    s = links.summary("spotify", "ytm")["spotify:a"]
    assert (s["dest"], s["done"], s["total"]) == ("PL9", 2, 3)


def test_migration_write_failure_is_reported(client, fake):
    fake.fail_add = True
    job = wait(client, client.post("/api/migrate", json={"refs": ["spotify:b"], "target": "ytm"}).json()["id"])
    assert job["counts"]["error"] == 1 and job["counts"]["ok"] == 0


def test_quota_stops_job(client, fake):
    def boom(t, kind="songs"): raise AppError("Cuota agotada", 429)
    fake.candidates = boom
    job = wait(client, client.post("/api/migrate", json={"refs": ["spotify:a"], "target": "ytm"}).json()["id"])
    assert job["status"] == "error" and job["error"] == "Cuota agotada" and job["counts"]["pending"] == 0


# ---------------------------------------------------------------- archivos y seguridad
def test_filenames():
    assert downloader.safe_filename('AC/DC: "¿Qué?" ') == "AC_DC_ _¿Qué__"
    assert downloader.safe_filename("CON") == "_CON" and downloader.safe_filename("...") == "Sin nombre"
    assert len(downloader.safe_filename("a" * 400)) <= 140


def test_folder_never_overwrites(tmp_path):
    (tmp_path / "Queen - Uno.mp3").write_bytes(b"mio")
    f = downloader.Folder(tmp_path)
    assert f.reserve(song("Uno", spotify_id="s1"), "mp3") == "Queen - Uno (2).mp3"
    f.record(song("Uno", spotify_id="s1"), "Queen - Uno (2).mp3")
    (tmp_path / "Queen - Uno (2).mp3").write_bytes(b"x")
    g = downloader.Folder(tmp_path)
    assert g.has(song("Uno", spotify_id="s1")) == "Queen - Uno (2).mp3" and g.has(song("Dos", spotify_id="s2")) is None


def test_local_only(client):
    assert client.get("/api/jobs", headers={"host": "evil.com"}).status_code == 403
    assert client.post("/api/migrate", json={}, headers={"origin": "https://evil.com"}).status_code == 403
    assert client.get("/api/library/..%2f..%2fetc/audio").status_code == 404
    assert client.get("/api/library/0000000000000000/audio").status_code == 404


def test_secret_never_leaves(client):
    bad = client.post("/api/spotify/config", json={"client_id": "a", "client_secret": "SECRETO", "redirect_uri": "http://localhost:8765/callback"})
    assert bad.status_code == 400 and "127.0.0.1" in bad.json()["error"]
    ok = client.post("/api/spotify/config", json={"client_id": "a", "client_secret": "SECRETO", "redirect_uri": BASE + "/callback"})
    assert ok.status_code == 200 and "SECRETO" not in client.get("/api/status").text
    r = client.get("/api/spotify/login", follow_redirects=False)
    assert r.headers["location"].startswith("https://accounts.spotify.com/authorize")
    r = client.get("/callback?code=x&state=falso", follow_redirects=False)
    assert "aviso" in r.headers["location"]


# ---------------------------------------------------------------- conversión y etiquetas (necesita ffmpeg, incluido)
@pytest.mark.parametrize("fmt, kbps", [("mp3", 128), ("mp3", 192), ("mp3", 320), ("m4a", 320)])
def test_convert_and_tags(tmp_path, fmt, kbps):
    import subprocess
    wav = tmp_path / "tono.wav"
    subprocess.run([downloader.ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "sine=d=2", str(wav)], check=True)
    out = tmp_path / f"x.{fmt}"
    downloader.convert(wav, out, fmt, kbps)
    if fmt == "mp3":
        assert round(MP3(out).info.bitrate / 1000) == kbps
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    downloader.write_tags(out, fmt, song("Ñandú", "Café Tacvba"), "Línea 1\nLínea 2", (png, "image/png"))
    info = library.read_tags(out)
    assert (info["title"], info["artist"], info["album"], info["year"], info["track"], info["duration"]) == ("Ñandú", "Café Tacvba", "Álbum", "1975", 1, 2)
    library._index["t"] = out
    assert library.lyrics("t") == "Línea 1\nLínea 2" and library.cover("t") == (png, "image/png")


def test_download_options(client, tmp_path, monkeypatch):
    from backend.jobs import manager
    monkeypatch.setattr(manager, "submit", lambda job, work: job)
    body = {"link": "https://music.youtube.com/watch?v=x", "folder": str(tmp_path)}
    assert client.post("/api/download", json={**body, "format": "flac"}).status_code >= 400
    assert client.post("/api/download", json={**body, "quality": 999}).status_code >= 400
    assert client.post("/api/download", json=body).json()["params"]["quality"] == 320
    assert client.post("/api/download", json={**body, "quality": 128}).json()["params"]["quality"] == 128
    assert client.post("/api/download", json={**body, "names": {body["link"]: "Peligro"}}).json()["title"] == "Peligro"


@pytest.mark.parametrize("fmt", ["mp3", "m4a", "flac", "ogg", "wav"])
def test_edit_tags(client, tmp_path, monkeypatch, fmt):
    import subprocess
    path = tmp_path / f"tema.{fmt}"
    subprocess.run([downloader.ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "sine=d=2", "-ac", "2", *(["-c:a", "libvorbis"] if fmt == "ogg" else []),
                    str(path)], check=True)
    if fmt in ("mp3", "m4a"):
        downloader.write_tags(path, fmt, song("Vieja", "Nadie"), "La letra", None)
    monkeypatch.setitem(library._index, "e", path)
    data = {"title": " Ñandú ", "artist": "Café Tacvba", "album": "Re", "year": "1994", "track": "03"}
    r = client.put("/api/library/e/tags", data=data)
    if fmt == "wav":
        assert r.status_code == 400 and "WAV" in r.json()["error"]
        return
    want = ("Ñandú", "Café Tacvba", "Re", "1994", 3, 2)
    read = lambda i: (i["title"], i["artist"], i["album"], i["year"], i["track"], i["duration"])
    assert r.status_code == 200 and read(r.json()) == want == read(library.read_tags(path))
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    r = client.put("/api/library/e/tags", data=data, files={"cover": ("x.png", png)})
    if fmt == "ogg":
        assert r.status_code == 400
    else:
        assert r.status_code == 200 and library.cover("e") == (png, "image/png")
    if fmt in ("mp3", "m4a"):
        assert library.lyrics("e") == "La letra"  # lo demás se conserva
        from mutagen import File
        assert File(path, easy=True)["albumartist"] == ["Café Tacvba"]
    # borrar un dato lo quita del archivo
    assert client.put("/api/library/e/tags", data={"title": "Solo"}).json()["artist"] == ""


def test_edit_tags_validates(client, tmp_path, monkeypatch):
    path = tmp_path / "x.mp3"
    path.write_bytes(b"no es audio")
    monkeypatch.setitem(library._index, "e", path)
    put = lambda files=None, **d: client.put("/api/library/e/tags", data=d, files=files)
    assert put(title=" ").status_code == 400
    assert put(title="a", year="94").status_code == 400 and put(title="a", track="x").status_code == 400
    assert put(title="a", files={"cover": ("x.png", b"<svg>")}).status_code == 400
    assert put(title="a").status_code == 400
    assert path.read_bytes() == b"no es audio"  # si no se puede, el archivo queda igual
    assert client.put("/api/library/noexiste/tags", data={"title": "a"}).status_code == 404


# ---------------------------------------------------------------- escuchar y letra
def test_synced_lyrics(monkeypatch):
    from backend import lyrics
    calls = []
    rows = [{"trackName": "La Misma Luna", "artistName": "Matisse", "duration": 260, "syncedLyrics": "[00:01.00] en vivo"},
            {"trackName": "La Misma Luna", "artistName": "Otro", "duration": 196, "syncedLyrics": "[00:01.00] otro"},
            {"trackName": "La misma luna", "artistName": "Matisse", "duration": 195, "syncedLyrics": "[00:01.00] bien"}]
    monkeypatch.setattr(lyrics, "_search", lambda t, a: calls.append((t, a)) or rows)
    assert lyrics.synced("La Misma Luna", "Matisse, Alguien", 196) == "[00:01.00] bien"
    assert lyrics.synced("Matisse - La Misma Luna (Video Oficial)", "MatisseVEVO", 196) == "[00:01.00] bien"
    assert lyrics.synced("La Misma Luna", "Matisse", 196) and calls == [("La Misma Luna", "Matisse")]  # guardada
    assert lyrics.synced("La Misma Luna", "Matisse", 100) is None and lyrics.synced("La Misma Luna", "Matisse", 100) is None
    assert len(calls) == 2


def test_search_retries_without_artists(monkeypatch):
    row = {"videoId": "aaaaaaaaaaa", "title": "Peligro", "duration_seconds": 222}
    replies = [[{**row, "artists": []}], [{**row, "artists": [{"name": "Reik"}]}]]

    class Fake:
        def search(self, *a, **k):
            return replies.pop(0)
    monkeypatch.setattr(ytmusic_service, "_anon", lambda: Fake())
    assert ytmusic_service.search("peligro")[0]["artists"] == ["Reik"] and not replies


def test_plain_fetch_explains_node_option():
    with pytest.raises(AppError, match="Node.js"):
        ytmusic_service.parse_headers('fetch("https://music.youtube.com/x", {"headers": {"accept": "*/*"}, "credentials": "include"});')


class GuestYT:
    """Así contesta YouTube cuando la sesión caducó: sin error HTTP, como a un invitado."""
    def get_account_info(self): raise KeyError("Unable to find 'activeAccountHeaderRenderer'")
    def get_playlist(self, *a, **k): raise KeyError("Unable to find 'contents' using path")
    def get_library_playlists(self, **k): return []


def test_expired_session_is_explained(monkeypatch):
    yt = ytmusic_service
    monkeypatch.setattr(yt, "_me", lambda: GuestYT())
    monkeypatch.setattr(yt, "connected", lambda: True)
    monkeypatch.setattr(yt, "_account", {"name": "Yo", "cover": None})
    for call in (lambda: yt.existing_ids("PL1"), yt.playlists, lambda: yt.find_playlist("x"), lambda: yt.playlist("PL1"), yt.account):
        with pytest.raises(AppError, match="caducó") as e:
            call()
        assert e.value.status == 401


def test_youtube_hiccup_is_not_expired(monkeypatch):
    class Alive(GuestYT):
        def get_account_info(self): return {"accountName": "Yo"}
    monkeypatch.setattr(ytmusic_service, "_me", lambda: Alive())
    monkeypatch.setattr(ytmusic_service, "_account", None)
    with pytest.raises(KeyError) as e:
        ytmusic_service.existing_ids("PL1")
    assert "inesperado" in friendly(e.value) and ytmusic_service.find_playlist("x") is None


def test_topic_channel():
    assert ytmusic_service.parse_track({"title": "Peligro", "artists": [{"name": "Reik - Topic"}]})["artists"] == ["Reik"]


def test_preview(client, tmp_path, monkeypatch):
    from backend import preview
    monkeypatch.setattr(preview, "FOLDER", tmp_path / "p")
    calls = []

    def fast(vid, folder):
        calls.append(vid)
        out = tmp_path / f"{vid}.src"
        out.write_bytes(b"x" * 100)
        return out
    monkeypatch.setattr(preview, "_fast", fast)
    url = "/api/preview/aaaaaaaaaaa/audio"
    r = client.get(url, headers={"range": "bytes=10-19"})
    assert r.status_code == 206 and len(r.content) == 10 and client.get(url).status_code == 200 and calls == ["aaaaaaaaaaa"]
    assert client.get(url, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.get("/api/preview/..%2fx/audio").status_code in (404, 422)
    for i in range(preview.KEEP + 3):
        client.get(f"/api/preview/bbbbbbbbb{i:02d}/audio")
    assert len(list((tmp_path / "p").iterdir())) == preview.KEEP
