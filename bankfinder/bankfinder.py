#!/usr/bin/env python3
"""Find OpenStreetMap benches in a native Tkinter desktop window."""

from __future__ import annotations

import io
import json
import math
import queue
import re
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from tkinter import ttk
from typing import Any, Callable, cast

from PIL import Image, ImageTk


APP_NAME = "Sitzbank Finder"
USER_AGENT = "SitzbankFinder/1.0 (macOS desktop app)"
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
TILE_SIZE = 256
START_LOCATION = (52.5200, 13.4050)
MIN_ZOOM = 3
MAX_ZOOM = 19
RADIUS_OPTIONS = ("250 m", "500 m", "1 km", "2 km", "5 km")
COLORS = {
    "background": "#f4f6f3",
    "panel": "#ffffff",
    "text": "#17251d",
    "muted": "#66756b",
    "accent": "#26734d",
    "accent_dark": "#1d5e3d",
    "accent_light": "#e9f4ed",
    "border": "#e4e9e5",
    "map_background": "#e8ede8",
    "error": "#a33b32",
}


@dataclass(frozen=True)
class Bench:
    osm_type: str
    osm_id: int
    latitude: float
    longitude: float
    tags: dict[str, str]
    distance: float


@dataclass(frozen=True)
class NetworkEvent:
    kind: str
    request_id: int = 0
    payload: object = None
    error: str = ""


def longitude_to_pixel(longitude: float, zoom: int) -> float:
    world_size = TILE_SIZE * (1 << zoom)
    return (longitude + 180.0) / 360.0 * world_size


def latitude_to_pixel(latitude: float, zoom: int) -> float:
    bounded_latitude = max(-85.05112878, min(85.05112878, latitude))
    sine = math.sin(math.radians(bounded_latitude))
    world_size = TILE_SIZE * (1 << zoom)
    return (0.5 - math.log((1 + sine) / (1 - sine)) / (4 * math.pi)) * world_size


def pixel_to_coordinates(x: float, y: float, zoom: int) -> tuple[float, float]:
    world_size = TILE_SIZE * (1 << zoom)
    longitude = (x / world_size * 360.0) % 360.0 - 180.0
    bounded_y = max(0.0, min(world_size, y))
    latitude = math.degrees(
        math.atan(math.sinh(math.pi * (1 - 2 * bounded_y / world_size)))
    )
    return latitude, longitude


def distance_in_metres(
    latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float
) -> float:
    earth_radius = 6_371_000
    lat_a, lat_b = math.radians(latitude_a), math.radians(latitude_b)
    lat_delta = math.radians(latitude_b - latitude_a)
    lon_delta = math.radians(longitude_b - longitude_a)
    haversine = (
        math.sin(lat_delta / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(lon_delta / 2) ** 2
    )
    return earth_radius * 2 * math.atan2(math.sqrt(haversine), math.sqrt(1 - haversine))


def parse_coordinates(value: str) -> tuple[float, float] | None:
    match = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", value)
    if not match:
        return None
    latitude, longitude = float(match.group(1)), float(match.group(2))
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("Bitte gültige Koordinaten eingeben (Breitengrad, Längengrad).")
    return latitude, longitude


def parse_benches(
    response: dict[str, Any], center: tuple[float, float]
) -> list[Bench]:
    if not isinstance(response, dict) or not isinstance(response.get("elements", []), list):
        raise ValueError("Die Overpass API hat ein ungültiges Antwortformat geliefert.")
    benches: list[Bench] = []
    for element in response.get("elements", []):
        if not isinstance(element, dict):
            continue
        if element.get("type") == "node":
            latitude, longitude = element.get("lat"), element.get("lon")
        else:
            location = element.get("center", {})
            if not isinstance(location, dict):
                continue
            latitude, longitude = location.get("lat"), location.get("lon")
        if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
            continue
        tags = element.get("tags", {})
        if not isinstance(tags, dict):
            tags = {}
        benches.append(
            Bench(
                osm_type=str(element.get("type", "node")),
                osm_id=int(element.get("id", 0)),
                latitude=float(latitude),
                longitude=float(longitude),
                tags={str(key): str(value) for key, value in tags.items()},
                distance=distance_in_metres(
                    center[0], center[1], float(latitude), float(longitude)
                ),
            )
        )
    return sorted(benches, key=lambda bench: bench.distance)


def format_distance(metres: float) -> str:
    if metres < 1000:
        return f"{round(metres)} m"
    return f"{metres / 1000:.1f}".replace(".", ",") + " km"


class BenchFinderApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("1180x760")
        self.root.minsize(900, 600)
        self.root.configure(bg=COLORS["background"])

        self.center = START_LOCATION
        self.zoom = 14
        self.radius = 500
        self.benches: list[Bench] = []
        self.selected_bench: Bench | None = None
        self.search_id = 0
        self.events: queue.Queue[NetworkEvent] = queue.Queue()
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bankfinder")
        self.geocode_lock = threading.Lock()
        self.last_geocode_request = 0.0
        self.tile_cache: OrderedDict[
            tuple[int, int, int], ImageTk.PhotoImage
        ] = OrderedDict()
        self.pending_tiles: set[tuple[int, int, int]] = set()
        self.failed_tiles: set[tuple[int, int, int]] = set()
        self.visible_images: list[tk.PhotoImage] = []
        self._drag_origin: tuple[float, float] | None = None
        self._drag_moved = False

        self._configure_styles()
        self._build_interface()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(100, self._poll_events)
        self.root.after(250, self._render_map)
        self.root.after(350, self._search_benches)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=COLORS["background"])
        style.configure("Panel.TFrame", background=COLORS["panel"])
        style.configure(
            "Title.TLabel",
            background=COLORS["panel"],
            foreground=COLORS["text"],
            font=("TkDefaultFont", 20, "bold"),
        )
        style.configure(
            "Subtitle.TLabel",
            background=COLORS["panel"],
            foreground=COLORS["muted"],
            font=("TkDefaultFont", 10),
        )
        style.configure(
            "Section.TLabel",
            background=COLORS["panel"],
            foreground=COLORS["text"],
            font=("TkDefaultFont", 12, "bold"),
        )
        style.configure(
            "Hint.TLabel",
            background=COLORS["panel"],
            foreground=COLORS["muted"],
            font=("TkDefaultFont", 9),
        )
        style.configure(
            "Accent.TButton",
            background=COLORS["accent"],
            foreground="#ffffff",
            padding=(10, 7),
            borderwidth=0,
            font=("TkDefaultFont", 10, "bold"),
        )
        style.map(
            "Accent.TButton",
            background=[("active", COLORS["accent_dark"]), ("disabled", "#a9b9ae")],
            foreground=[("disabled", "#f7f8f7")],
        )
        style.configure("TCombobox", padding=5)

    def _build_interface(self) -> None:
        self.sidebar = ttk.Frame(self.root, style="Panel.TFrame", width=360)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        ttk.Frame(self.root, width=1, style="TFrame").pack(side="left", fill="y")

        self.map_frame = ttk.Frame(self.root, style="TFrame")
        self.map_frame.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(
            self.map_frame,
            bg=COLORS["map_background"],
            highlightthickness=0,
            cursor="crosshair",
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _event: self._render_map())
        self.canvas.bind("<ButtonPress-1>", self._start_drag)
        self.canvas.bind("<B1-Motion>", self._drag_map)
        self.canvas.bind("<ButtonRelease-1>", self._finish_drag)
        self.canvas.bind("<MouseWheel>", self._mouse_wheel)

        header = ttk.Frame(self.sidebar, style="Panel.TFrame", padding=(22, 22, 22, 15))
        header.pack(fill="x")
        ttk.Label(header, text="Sitzbank Finder", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Finde Sitzgelegenheiten in deiner Umgebung.",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(5, 0))

        search_area = ttk.Frame(self.sidebar, style="Panel.TFrame", padding=(22, 0, 22, 15))
        search_area.pack(fill="x")
        ttk.Label(search_area, text="Ort oder Adresse", style="Section.TLabel").pack(
            anchor="w", pady=(0, 8)
        )
        self.location_var = tk.StringVar()
        self.location_entry = ttk.Entry(search_area, textvariable=self.location_var)
        self.location_entry.pack(fill="x", ipady=5)
        self.location_entry.insert(0, "Berlin-Mitte")
        self.location_entry.bind("<Return>", lambda _event: self._search_location())
        self.location_entry.bind("<FocusIn>", self._clear_default_location)

        controls = ttk.Frame(search_area, style="Panel.TFrame")
        controls.pack(fill="x", pady=(9, 0))
        self.radius_var = tk.StringVar(value="500 m")
        self.radius_box = ttk.Combobox(
            controls,
            textvariable=self.radius_var,
            values=RADIUS_OPTIONS,
            state="readonly",
            width=9,
        )
        self.radius_box.pack(side="left")
        self.radius_box.bind("<<ComboboxSelected>>", self._set_radius)
        self.search_button = ttk.Button(
            controls,
            text="Ort suchen",
            style="Accent.TButton",
            command=self._search_location,
        )
        self.search_button.pack(side="right", fill="x", expand=True, padx=(8, 0))
        ttk.Label(
            search_area,
            text="Oder klicke auf die Karte, um dort zu suchen.",
            style="Hint.TLabel",
        ).pack(anchor="w", pady=(8, 0))

        results_header = ttk.Frame(self.sidebar, style="Panel.TFrame", padding=(22, 5, 22, 8))
        results_header.pack(fill="x")
        self.results_title = ttk.Label(
            results_header, text="Sitzbänke in der Nähe", style="Section.TLabel"
        )
        self.results_title.pack(side="left")
        self.count_var = tk.StringVar(value="–")
        ttk.Label(results_header, textvariable=self.count_var, style="Hint.TLabel").pack(
            side="right"
        )

        self.list_outer = ttk.Frame(self.sidebar, style="Panel.TFrame")
        self.list_outer.pack(fill="both", expand=True, padx=(22, 12))
        self.list_canvas = tk.Canvas(
            self.list_outer, bg=COLORS["panel"], highlightthickness=0, borderwidth=0
        )
        self.list_scrollbar = ttk.Scrollbar(
            self.list_outer, orient="vertical", command=self.list_canvas.yview
        )
        self.list_canvas.configure(yscrollcommand=self.list_scrollbar.set)
        self.list_scrollbar.pack(side="right", fill="y")
        self.list_canvas.pack(side="left", fill="both", expand=True)
        self.list_content = ttk.Frame(self.list_canvas, style="Panel.TFrame")
        self.list_window = self.list_canvas.create_window(
            (0, 0), window=self.list_content, anchor="nw"
        )
        self.list_content.bind(
            "<Configure>",
            lambda _event: self.list_canvas.configure(
                scrollregion=self.list_canvas.bbox("all")
            ),
        )
        self.list_canvas.bind(
            "<Configure>",
            lambda event: self.list_canvas.itemconfigure(self.list_window, width=event.width),
        )

        self.status_var = tk.StringVar(value="Startpunkt: Berlin-Mitte")
        self.status_label = tk.Label(
            self.sidebar,
            textvariable=self.status_var,
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("TkDefaultFont", 9),
            anchor="w",
            justify="left",
            wraplength=310,
            padx=22,
            pady=8,
        )
        self.status_label.pack(fill="x")

        self.detail_frame = ttk.Frame(
            self.sidebar,
            style="Panel.TFrame",
            padding=(22, 8, 22, 18),
        )
        self.detail_frame.pack(fill="x")
        ttk.Separator(self.detail_frame).pack(fill="x", pady=(0, 12))
        self.detail_title = ttk.Label(
            self.detail_frame, text="Sitzbank auswählen", style="Section.TLabel"
        )
        self.detail_title.pack(anchor="w")
        self.detail_text = ttk.Label(
            self.detail_frame,
            text="Klicke auf einen Eintrag oder Kartenmarker für Details.",
            style="Hint.TLabel",
            wraplength=310,
            justify="left",
        )
        self.detail_text.pack(anchor="w", pady=(4, 9))
        self.directions_button = ttk.Button(
            self.detail_frame,
            text="In Apple Karten öffnen",
            command=self._open_directions,
            state="disabled",
        )
        self.directions_button.pack(anchor="w")

        self.map_toolbar = ttk.Frame(self.map_frame, style="Panel.TFrame", padding=3)
        self.map_toolbar.place(x=16, y=16)
        ttk.Button(self.map_toolbar, text="+", width=3, command=lambda: self._change_zoom(1)).pack(
            side="top"
        )
        ttk.Button(self.map_toolbar, text="−", width=3, command=lambda: self._change_zoom(-1)).pack(
            side="top", pady=(2, 0)
        )
        self.search_area_button = ttk.Button(
            self.map_frame,
            text="Diesen Bereich durchsuchen",
            style="Accent.TButton",
            command=self._search_map_area,
        )
        self.search_area_button.place(relx=1.0, x=-16, y=16, anchor="ne")

    def _clear_default_location(self, _event: tk.Event) -> None:
        if self.location_var.get() == "Berlin-Mitte":
            self.location_entry.delete(0, "end")

    def _set_radius(self, _event: tk.Event | None = None) -> None:
        value = self.radius_var.get().replace(" ", "").replace("km", "000").replace("m", "")
        self.radius = int(value)
        self._search_benches()

    def _search_location(self) -> None:
        query = self.location_var.get().strip()
        if not query:
            self._set_status("Bitte einen Ort, eine Adresse oder Koordinaten eingeben.", error=True)
            self.location_entry.focus_set()
            return
        try:
            coordinates = parse_coordinates(query)
        except ValueError as error:
            self._set_status(str(error), error=True)
            return
        if coordinates is not None:
            self.center = coordinates
            self._render_map()
            self._search_benches()
            return
        self._set_status(f"Suche nach „{query}“…")
        self.search_button.configure(state="disabled")
        self.location_entry.configure(state="disabled")
        self._start_worker(self._geocode_location, query)

    def _geocode_location(self, query: str) -> None:
        with self.geocode_lock:
            delay = 1.0 - (time.monotonic() - self.last_geocode_request)
            if delay > 0:
                time.sleep(delay)
            self.last_geocode_request = time.monotonic()
        parameters = urllib.parse.urlencode(
            {"q": query, "format": "jsonv2", "limit": 1}
        )
        request = urllib.request.Request(
            f"{NOMINATIM_URL}?{parameters}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                results = json.loads(response.read().decode("utf-8"))
            if not results:
                raise ValueError("Kein passender Ort gefunden. Bitte die Suche anpassen.")
            location = results[0]
            coordinates = (float(location["lat"]), float(location["lon"]))
            display_name = str(location.get("display_name", query))
            self.events.put(NetworkEvent("geocode", payload=(coordinates, display_name)))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as error:
            self.events.put(NetworkEvent("geocode_error", error=self._error_message(error)))

    def _search_benches(self) -> None:
        self.search_id += 1
        request_id = self.search_id
        self.benches = []
        self.selected_bench = None
        self._render_results()
        self._render_map()
        self._set_status(
            f"Suche Sitzbänke im Umkreis von {format_distance(self.radius)}…"
        )
        center = self.center
        radius = self.radius
        self._start_worker(self._fetch_benches, request_id, center, radius)

    def _search_map_area(self) -> None:
        self.location_var.set(f"{self.center[0]:.5f}, {self.center[1]:.5f}")
        self._search_benches()

    def _fetch_benches(
        self, request_id: int, center: tuple[float, float], radius: int
    ) -> None:
        query = (
            f'[out:json][timeout:30];nwr["amenity"="bench"]'
            f"(around:{radius},{center[0]:.6f},{center[1]:.6f});out center tags;"
        )
        request = urllib.request.Request(
            OVERPASS_URL,
            data=urllib.parse.urlencode({"data": query}).encode("utf-8"),
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                payload = json.loads(response.read().decode("utf-8"))
            benches = parse_benches(payload, center)
            self.events.put(
                NetworkEvent("benches", request_id=request_id, payload=benches)
            )
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            ValueError,
            KeyError,
        ) as error:
            self.events.put(
                NetworkEvent(
                    "benches_error",
                    request_id=request_id,
                    error=self._error_message(error),
                )
            )

    def _start_worker(self, target: Callable[..., None], *args: object) -> None:
        self.executor.submit(target, *args)

    def _poll_events(self) -> None:
        needs_render = False
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if event.kind == "tile":
                key, image_data = cast(tuple[tuple[int, int, int], bytes], event.payload)
                self.pending_tiles.discard(key)
                try:
                    image = Image.open(io.BytesIO(image_data))
                    image.load()
                    tk_image = ImageTk.PhotoImage(image, master=self.root)
                except (OSError, tk.TclError) as error:
                    self.failed_tiles.add(key)
                    self._set_status(f"Eine Kartenkachel konnte nicht angezeigt werden: {error}", error=True)
                else:
                    self.tile_cache[key] = tk_image
                    self.tile_cache.move_to_end(key)
                    while len(self.tile_cache) > 400:
                        self.tile_cache.popitem(last=False)
                    needs_render = True
            elif event.kind == "tile_error":
                key = cast(tuple[int, int, int], event.payload)
                self.pending_tiles.discard(key)
                self.failed_tiles.add(key)
                self._set_status(f"Kartenkacheln nicht erreichbar: {event.error}", error=True)
            elif event.kind == "benches" and event.request_id == self.search_id:
                self.benches = cast(list[Bench], event.payload)
                self._render_results()
                self._set_status(
                    f"{len(self.benches)} Sitzbänke im Umkreis von "
                    f"{format_distance(self.radius)} gefunden."
                )
                needs_render = True
            elif event.kind == "benches_error" and event.request_id == self.search_id:
                self._set_status(f"OpenStreetMap-Suche fehlgeschlagen: {event.error}", error=True)
            elif event.kind == "geocode":
                coordinates, display_name = cast(
                    tuple[tuple[float, float], str], event.payload
                )
                self.search_button.configure(state="normal")
                self.location_entry.configure(state="normal")
                self.location_var.set(display_name)
                self.center = coordinates
                self._render_map()
                self._search_benches()
            elif event.kind == "geocode_error":
                self.search_button.configure(state="normal")
                self.location_entry.configure(state="normal")
                self._set_status(f"Ortssuche fehlgeschlagen: {event.error}", error=True)
        if needs_render:
            self._render_map()
        self.root.after(100, self._poll_events)

    def _render_results(self) -> None:
        for child in self.list_content.winfo_children():
            child.destroy()
        self.count_var.set(str(len(self.benches)))
        if not self.benches:
            ttk.Label(
                self.list_content,
                text="Noch keine Ergebnisse.\n\nKlicke auf „Diesen Bereich durchsuchen“ "
                "oder gib oben einen Ort ein.",
                style="Hint.TLabel",
                wraplength=280,
                justify="left",
            ).pack(anchor="w", pady=12)
            return
        for bench in self.benches:
            self._make_result_row(bench)

    def _make_result_row(self, bench: Bench) -> None:
        is_selected = bench == self.selected_bench
        background = COLORS["accent_light"] if is_selected else COLORS["panel"]
        row = tk.Frame(
            self.list_content,
            bg=background,
            highlightthickness=1,
            highlightbackground=COLORS["border"],
            padx=11,
            pady=9,
        )
        row.pack(fill="x", pady=(0, 7), padx=(0, 5))

        name = bench.tags.get("name") or bench.tags.get("ref") or "Sitzbank"
        tk.Label(
            row,
            text=name,
            bg=background,
            fg=COLORS["text"],
            font=("TkDefaultFont", 10, "bold"),
            anchor="w",
        ).pack(fill="x")
        facts = [format_distance(bench.distance)]
        if bench.tags.get("seats"):
            facts.append(f"{bench.tags['seats']} Sitzplätze")
        if bench.tags.get("backrest") == "yes":
            facts.append("mit Rückenlehne")
        elif bench.tags.get("backrest") == "no":
            facts.append("ohne Rückenlehne")
        if bench.tags.get("covered") == "yes":
            facts.append("überdacht")
        tk.Label(
            row,
            text=" · ".join(facts),
            bg=background,
            fg=COLORS["muted"],
            font=("TkDefaultFont", 9),
            anchor="w",
            justify="left",
            wraplength=275,
        ).pack(fill="x", pady=(4, 0))
        row.bind("<Button-1>", lambda _event, item=bench: self._select_bench(item))
        for child in row.winfo_children():
            child.bind("<Button-1>", lambda _event, item=bench: self._select_bench(item))

    def _select_bench(self, bench: Bench) -> None:
        self.selected_bench = bench
        self.detail_title.configure(text=bench.tags.get("name") or "Sitzbank")
        details = [format_distance(bench.distance)]
        for key, label in (
            ("seats", "Sitzplätze"),
            ("backrest", "Rückenlehne"),
            ("material", "Material"),
            ("covered", "Überdachung"),
            ("wheelchair", "Rollstuhlzugang"),
            ("operator", "Betreiber"),
        ):
            value = bench.tags.get(key)
            if value:
                details.append(f"{label}: {value}")
        self.detail_text.configure(text=" · ".join(details))
        self.directions_button.configure(state="normal")
        self._render_results()
        self._render_map()

    def _open_directions(self) -> None:
        if self.selected_bench is None:
            return
        destination = (
            f"{self.selected_bench.latitude:.6f},{self.selected_bench.longitude:.6f}"
        )
        webbrowser.open(f"https://maps.apple.com/?daddr={destination}")

    def _set_status(self, message: str, error: bool = False) -> None:
        self.status_var.set(message)
        self.status_label.configure(fg=COLORS["error"] if error else COLORS["muted"])

    def _render_map(self) -> None:
        if not self.canvas.winfo_exists():
            return
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width < 2 or height < 2:
            return
        self.canvas.delete("all")
        self.visible_images = []
        world_size = TILE_SIZE * (1 << self.zoom)
        center_x = longitude_to_pixel(self.center[1], self.zoom)
        center_y = latitude_to_pixel(self.center[0], self.zoom)
        top_left_x, top_left_y = center_x - width / 2, center_y - height / 2
        first_tile_x = math.floor(top_left_x / TILE_SIZE)
        last_tile_x = math.floor((top_left_x + width) / TILE_SIZE)
        first_tile_y = max(0, math.floor(top_left_y / TILE_SIZE))
        last_tile_y = min(
            (1 << self.zoom) - 1,
            math.floor((top_left_y + height) / TILE_SIZE),
        )
        tile_count = 1 << self.zoom
        for tile_y in range(first_tile_y, last_tile_y + 1):
            for tile_x in range(first_tile_x, last_tile_x + 1):
                key = (self.zoom, tile_x % tile_count, tile_y)
                screen_x = tile_x * TILE_SIZE - top_left_x
                screen_y = tile_y * TILE_SIZE - top_left_y
                image = self.tile_cache.get(key)
                if image is not None:
                    self.tile_cache.move_to_end(key)
                    self.visible_images.append(image)
                    self.canvas.create_image(
                        screen_x, screen_y, image=image, anchor="nw", tags="tile"
                    )
                elif key not in self.failed_tiles:
                    self.canvas.create_rectangle(
                        screen_x,
                        screen_y,
                        screen_x + TILE_SIZE,
                        screen_y + TILE_SIZE,
                        fill=COLORS["map_background"],
                        outline="#dce4dc",
                        tags="tile",
                    )
                    self._request_tile(key)
        self._draw_markers(center_x, center_y, width, height, world_size)
        self.canvas.create_text(
            width - 9,
            height - 8,
            text="© OpenStreetMap-Mitwirkende",
            anchor="se",
            fill="#38483e",
            font=("TkDefaultFont", 9, "bold"),
            tags="attribution",
        )

    def _request_tile(self, key: tuple[int, int, int]) -> None:
        if key in self.pending_tiles or key in self.failed_tiles or key in self.tile_cache:
            return
        self.pending_tiles.add(key)
        self.executor.submit(self._fetch_tile, key)

    def _fetch_tile(self, key: tuple[int, int, int]) -> None:
        zoom, x, y = key
        request = urllib.request.Request(
            TILE_URL.format(z=zoom, x=x, y=y),
            headers={"User-Agent": USER_AGENT, "Accept": "image/png"},
        )
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                image_data = response.read()
            self.events.put(
                NetworkEvent("tile", payload=(key, image_data))
            )
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            self.events.put(
                NetworkEvent("tile_error", payload=key, error=self._error_message(error))
            )

    def _draw_markers(
        self, center_x: float, center_y: float, width: int, height: int, world_size: float
    ) -> None:
        for bench in self.benches:
            x = longitude_to_pixel(bench.longitude, self.zoom)
            x_offset = (x - center_x + world_size / 2) % world_size - world_size / 2
            screen_x = width / 2 + x_offset
            screen_y = height / 2 + latitude_to_pixel(bench.latitude, self.zoom) - center_y
            if not (-18 <= screen_x <= width + 18 and -18 <= screen_y <= height + 18):
                continue
            tag = f"bench_{bench.osm_type}_{bench.osm_id}"
            selected = bench == self.selected_bench
            radius = 9 if selected else 7
            self.canvas.create_oval(
                screen_x - radius,
                screen_y - radius,
                screen_x + radius,
                screen_y + radius,
                fill="#e88a39" if selected else COLORS["accent"],
                outline="#ffffff",
                width=2,
                tags=("bench", tag),
            )
        self.canvas.create_oval(
            width / 2 - 7,
            height / 2 - 7,
            width / 2 + 7,
            height / 2 + 7,
            fill="#2776d2",
            outline="#ffffff",
            width=3,
            tags="search_center",
        )

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_origin = (event.x, event.y)
        self._drag_moved = False

    def _drag_map(self, event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        old_x, old_y = self._drag_origin
        delta_x, delta_y = event.x - old_x, event.y - old_y
        if abs(delta_x) > 2 or abs(delta_y) > 2:
            self._drag_moved = True
        if self._drag_moved:
            center_x = longitude_to_pixel(self.center[1], self.zoom) - delta_x
            center_y = latitude_to_pixel(self.center[0], self.zoom) - delta_y
            self.center = pixel_to_coordinates(center_x, center_y, self.zoom)
            self._drag_origin = (event.x, event.y)
            self._render_map()

    def _finish_drag(self, event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        if not self._drag_moved:
            marker = self._marker_at(event.x, event.y)
            if marker is not None:
                self._select_bench(marker)
            else:
                width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
                latitude, longitude = pixel_to_coordinates(
                    longitude_to_pixel(self.center[1], self.zoom) + event.x - width / 2,
                    latitude_to_pixel(self.center[0], self.zoom) + event.y - height / 2,
                    self.zoom,
                )
                self.center = (latitude, longitude)
                self.location_var.set(f"{latitude:.5f}, {longitude:.5f}")
                self._render_map()
                self._search_benches()
        self._drag_origin = None

    def _marker_at(self, x: int, y: int) -> Bench | None:
        for item in reversed(self.canvas.find_overlapping(x - 10, y - 10, x + 10, y + 10)):
            for tag in self.canvas.gettags(item):
                if tag.startswith("bench_"):
                    _, osm_type, osm_id = tag.split("_", 2)
                    return next(
                        (
                            bench
                            for bench in self.benches
                            if bench.osm_type == osm_type and str(bench.osm_id) == osm_id
                        ),
                        None,
                    )
        return None

    def _change_zoom(self, delta: int) -> None:
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom + delta))
        self.failed_tiles.clear()
        self._render_map()

    def _mouse_wheel(self, event: tk.Event) -> None:
        if event.delta:
            self._change_zoom(1 if event.delta > 0 else -1)

    @staticmethod
    def _error_message(error: Exception) -> str:
        if isinstance(error, urllib.error.HTTPError):
            return f"HTTP {error.code} {error.reason}"
        if isinstance(error, urllib.error.URLError):
            return str(error.reason)
        return str(error)

    def _close(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    BenchFinderApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()