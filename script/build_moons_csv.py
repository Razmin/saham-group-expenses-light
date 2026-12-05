#!/usr/bin/env python3
"""
Builds moons.csv and moon_planets.csv for the planet explorer from three NASA/JPL Solar System Dynamics pages:

  mean elements        https://ssd.jpl.nasa.gov/sats/elem/sep.html
  physical parameters  https://ssd.jpl.nasa.gov/sats/phys_par/sep.html
  discovery            https://ssd.jpl.nasa.gov/sats/discovery.html

Standard library only. Run:   python3 build_moons_csv.py
If a page cannot be read:     python3 build_moons_csv.py --dump     (saves the pages to ./jpl_pages/)
Offline, from saved pages:    python3 build_moons_csv.py --from-dir jpl_pages

Nothing is calculated into the numbers: every orbital value is copied as JPL prints it, in the frame JPL printed it
in. The checks at the end are there so a changed page layout fails loudly instead of producing a quietly wrong file.
"""

import argparse
import csv
import datetime
import difflib
import math
import re
import sys
import urllib.request
from html.parser import HTMLParser

URLS = {
    "elem": "https://ssd.jpl.nasa.gov/sats/elem/sep.html",
    "phys": "https://ssd.jpl.nasa.gov/sats/phys_par/sep.html",
    "disc": "https://ssd.jpl.nasa.gov/sats/discovery.html",
}

PLANETS = {"Earth": 3, "Mars": 4, "Jupiter": 5, "Saturn": 6, "Uranus": 7, "Neptune": 8}

# Equatorial radius in km (IAU 2015, as on the NASA Planetary Fact Sheet). Typed in, not read from JPL: check them.
EQUATORIAL_RADIUS_KM = {"Earth": 6378.137, "Mars": 3396.19, "Jupiter": 71492.0,
                        "Saturn": 60268.0, "Uranus": 25559.0, "Neptune": 24764.0}

# Direction of the planet's spin axis (ICRF, J2000), from the IAU 2015 report (pck00011.tpc), the same numbers as
# PlanetSunData. Uranus is flipped: JPL measures its moons' orbits from the pole they turn about, which is the
# opposite end of the IAU north pole. Only used for tables JPL prints in the "equatorial" frame.
SPIN_POLE = {"Earth": (0.0, 90.0), "Mars": (317.269202, 54.432516), "Jupiter": (268.056595, 64.495303),
             "Saturn": (40.589, 83.537), "Uranus": (257.311 - 180.0, 15.175), "Neptune": (299.36, 43.46)}

# The pole of the ecliptic in the ICRF.
OBLIQUITY = 23.4392911
ECLIPTIC_POLE = (270.0, 90.0 - OBLIQUITY)

# Regular moons lie inside this distance (km) and there is a wide empty gap before the first irregular one.
REGULAR_LIMIT_KM = {"Earth": 1e9, "Mars": 1e9, "Jupiter": 3.0e6, "Saturn": 5.0e6, "Uranus": 1.0e6, "Neptune": 1.0e6}

MAJOR = {"Moon", "Phobos", "Deimos", "Io", "Europa", "Ganymede", "Callisto",
         "Mimas", "Enceladus", "Tethys", "Dione", "Rhea", "Titan", "Iapetus",
         "Ariel", "Umbriel", "Titania", "Oberon", "Miranda", "Triton"}

# JPL spells these differently from the IAU/discovery list. Matched by closeness and printed for review.
FUZZY_CUTOFF = 0.88


# ---------------------------------------------------------------- reading the pages

class PageReader(HTMLParser):
    """Turns a page into a list of ("text", line) and ("table", rows) in reading order."""
    BLOCK = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section", "article",
             "header", "footer", "nav", "dl", "dt", "dd", "pre", "tr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.events = []
        self.line = []
        self.in_table = 0
        self.rows = []
        self.row = None
        self.cell = None
        self.skip = 0

    def flush(self):
        text = " ".join("".join(self.line).split())
        self.line = []
        if text:
            self.events.append(("text", text))

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "table":
            if self.in_table == 0:
                self.flush()
                self.rows = []
            self.in_table += 1
        elif self.in_table and tag == "tr":
            self.row = []
        elif self.in_table and tag in ("td", "th"):
            self.cell = []
        elif self.in_table and tag == "br" and self.cell is not None:
            self.cell.append(" ")
        elif not self.in_table and tag in self.BLOCK:
            self.flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag == "table":
            self.in_table -= 1
            if self.in_table == 0:
                self.events.append(("table", self.rows))
        elif self.in_table and tag in ("td", "th"):
            if self.row is not None and self.cell is not None:
                self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif self.in_table and tag == "tr":
            if self.row:
                self.rows.append(self.row)
            self.row = None
        elif not self.in_table and tag in self.BLOCK:
            self.flush()

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_table:
            if self.cell is not None:
                self.cell.append(data)
        else:
            self.line.append(data)

    def close(self):
        super().close()
        self.flush()


def read_events(html):
    reader = PageReader()
    reader.feed(html)
    reader.close()
    return reader.events


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (moon data builder)"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


# ---------------------------------------------------------------- small helpers

def first_number(text):
    """The first number in a cell like '1821.49 ±0.50 [1]'. None for '-', 'n/a' or nothing."""
    match = re.search(r"[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?", text.replace("<", ""))
    return match.group(0) if match else None


def plain(number_text):
    """JPL's own digits, with a trailing point removed ('384400.' becomes '384400')."""
    if number_text is None:
        return ""
    return number_text[:-1] if number_text.endswith(".") else number_text


def key_of(name):
    """Matches 'S2010_J_1', 'S/2010 J1' and 'S/2010 J 1' to one key, and names by their letters."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def julian_day(year, month, day, fraction):
    return datetime.date(year, month, day).toordinal() + 1721424.5 + fraction


def designation_from_jpl(name):
    """'S2010_J_1' -> 'S/2010 J1'. Returns None for a real name."""
    match = re.fullmatch(r"S(\d{4})_([JSUN])_?(\d+)", name)
    return "S/%s %s%s" % (match.group(1), match.group(2), match.group(3)) if match else None


# ---------------------------------------------------------------- mean elements

def parse_elements(events):
    """Every row of every mean-element table, with the frame, epoch and (for Laplace planes) the pole."""
    rows = []
    planet = None
    context = []
    for kind, value in events:
        if kind == "text":
            heading = re.match(r"^Satellites of (\w+)\W*$", value)
            if heading:
                planet = heading.group(1)
                context = []
            else:
                context.append(value)
            continue
        header = value[0] if value else []
        is_elements = (len(header) >= 9 and header[0].startswith("Satellite")
                       and header[2].split()[0] == "a" and header[8].split()[0] == "P")
        if not is_elements or planet not in PLANETS:
            context = []
            continue
        text = " ".join(context)
        if "Laplace" in text:
            frame = "laplace"
        elif "equatorial" in text:
            frame = "equatorial"
        elif "ecliptic" in text:
            frame = "ecliptic"
        else:
            raise SystemExit("Could not tell the frame of a %s table. Context: %r" % (planet, text[:200]))
        epoch = re.search(r"Epoch:\s*(\d{4})-(\d{2})-(\d{2})(\.\d+)?\s*TDB", text)
        if not epoch:
            raise SystemExit("No epoch found for a %s table. Context: %r" % (planet, text[:200]))
        epoch_jd = julian_day(int(epoch.group(1)), int(epoch.group(2)), int(epoch.group(3)),
                              float(epoch.group(4) or 0))
        ephemeris = re.search(r"Ephemeris:\s*([A-Z]{3}\d{3}|DE\d+/LE\d+)", text)
        ra_col = next((i for i, h in enumerate(header) if h.startswith("R.A.")), None)
        dec_col = next((i for i, h in enumerate(header) if h.startswith("Dec.")), None)
        for cells in value[1:]:
            if len(cells) < 9:
                continue
            n = [first_number(c) if i >= 2 else None for i, c in enumerate(cells[:9])]
            if frame == "ecliptic":
                pole = ECLIPTIC_POLE
            elif frame == "equatorial":
                pole = SPIN_POLE[planet]
            else:
                if ra_col is None or dec_col is None:
                    raise SystemExit("A Laplace table for %s has no R.A. / Dec. columns." % planet)
                pole = (float(first_number(cells[ra_col])), float(first_number(cells[dec_col])))
            rows.append({"planet": planet, "raw_name": cells[0], "jpl_id": cells[1], "frame": frame,
                         "epoch_jd": epoch_jd, "ephemeris": ephemeris.group(1) if ephemeris else "",
                         "pole": pole, "a": n[2], "e": n[3], "w": n[4], "M": n[5], "i": n[6], "node": n[7],
                         "P": n[8]})
        context = []
    return rows


# ---------------------------------------------------------------- physical parameters

def parse_physical(events):
    """Mean radius by (planet, name key), and each planet's GM."""
    radius = {}
    planet_gm = {}
    planet = None
    for kind, value in events:
        if kind == "text":
            heading = re.match(r"^Satellites of (\w+)\W*$", value)
            if heading:
                planet = heading.group(1)
            gm = re.search(r"Planet GM:\s*([\d.]+)", value)
            if gm and planet:
                planet_gm[planet] = gm.group(1)
            continue
        header = value[0] if value else []
        if planet not in PLANETS or not header or not header[0].startswith("Satellite"):
            continue
        col = next((i for i, h in enumerate(header) if h.startswith("Mean Radius")), None)
        if col is None:
            continue
        for cells in value[1:]:
            if len(cells) > col and first_number(cells[col]):
                radius[(planet, key_of(cells[0]))] = plain(first_number(cells[col]))
    return radius, planet_gm


# ---------------------------------------------------------------- discovery

ROW = re.compile(r"^(?:(?P<roman>[IVXL]+)\s+)?(?P<name>(?!S/)[A-Z][A-Za-z']+)?\s*"
                 r"(?P<desig>S/\d{4} [A-Z]\d+(?: = S/\d{4} [A-Z]\d+)*)?\s*"
                 r"(?P<years>\d{4}(?:, \d{4})*)\s+(?P<rest>.+)$")
REFERENCE = re.compile(r"\s(?:IAU WGPSN|IAUC|MPEC|CBET)\b.*$")


def parse_discovery(events):
    lines = []
    for kind, value in events:
        if kind == "text":
            lines.append(value)
        else:
            lines.extend(" ".join(row) for row in value)
    planet = None
    expected = {}
    moons = []
    ignored = []
    for line in lines:
        header = re.fullmatch(r"Satellites of (?:Dwarf Planet )?(\w+): (\d+)", line)
        if header:
            planet = header.group(1)
            expected[planet] = int(header.group(2))
            continue
        if planet not in PLANETS:
            continue
        match = ROW.match(line)
        if not match or (not match.group("name") and not match.group("desig")):
            if "S/" in line or re.match(r"^[IVXL]+ ", line):
                ignored.append(line)
            continue
        years = match.group("years").split(", ")
        who = REFERENCE.sub("", match.group("rest")).strip()
        who = re.sub(r"\s*\(\d{4}\)", "", who)
        people = [p.strip() for p in who.split(",") if p.strip()]
        discoverer = people[0] if people else ""
        if len(people) > 1:
            discoverer += " et al."
        desig = match.group("desig")
        moons.append({"planet": planet, "name": match.group("name") or "",
                      "designation": desig.split(" = ")[0] if desig else "",
                      "year": years[-1], "discoverer": discoverer.replace(",", ";")})
    return moons, expected, ignored


# ---------------------------------------------------------------- orbit geometry (for the checks only)

def unit_pole(ra, dec):
    a, d = math.radians(ra), math.radians(dec)
    return (math.cos(d) * math.cos(a), math.cos(d) * math.sin(a), math.sin(d))


def dot(u, v):
    return sum(x * y for x, y in zip(u, v))


def cross(u, v):
    return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])


def orbit_normal(pole, inclination, node):
    """The orbit's pole in the ICRF. The node is measured from where the reference plane crosses the ICRF equator."""
    ra, dec = pole
    p = unit_pole(ra, dec)
    a = math.radians(ra)
    e1 = (-math.sin(a), math.cos(a), 0.0)
    e2 = cross(p, e1)
    i, n = math.radians(inclination), math.radians(node)
    return tuple(math.cos(i) * p[k] + math.sin(i) * (math.sin(n) * e1[k] - math.cos(n) * e2[k]) for k in range(3))


def angle_deg(u, v):
    return math.degrees(math.acos(max(-1.0, min(1.0, dot(u, v)))))


def ecliptic_inclination(row):
    normal = orbit_normal(row["pole"], float(row["i"]), float(row["node"]))
    return angle_deg(normal, unit_pole(*ECLIPTIC_POLE))


def spin_angle(row):
    """0 is with the planet's spin, 180 against it."""
    normal = orbit_normal(row["pole"], float(row["i"]), float(row["node"]))
    return angle_deg(normal, unit_pole(*SPIN_POLE[row["planet"]]))


# ---------------------------------------------------------------- putting it together

def main():
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--dump", action="store_true", help="save the three pages to ./jpl_pages/")
    args.add_argument("--from-dir", help="read elem.html, phys.html and disc.html from this folder")
    options = args.parse_args()

    pages = {}
    for name, url in URLS.items():
        if options.from_dir:
            with open("%s/%s.html" % (options.from_dir, name), encoding="utf-8") as handle:
                pages[name] = handle.read()
        else:
            print("Reading", url)
            pages[name] = fetch(url)
    if options.dump:
        import os
        os.makedirs("jpl_pages", exist_ok=True)
        for name, html in pages.items():
            with open("jpl_pages/%s.html" % name, "w", encoding="utf-8") as handle:
                handle.write(html)
        print("Saved the pages in ./jpl_pages/")

    elements = parse_elements(read_events(pages["elem"]))
    radius, planet_gm = parse_physical(read_events(pages["phys"]))
    discovered, expected, ignored = parse_discovery(read_events(pages["disc"]))
    if not elements or not discovered:
        raise SystemExit("Read %d element rows and %d discovery rows. The page layout has probably changed: "
                         "run with --dump and send me the first part of jpl_pages/*.html." %
                         (len(elements), len(discovered)))

    problems = []

    # A moon that is in two tables (Puck is) keeps its newest orbit.
    best = {}
    dropped = []
    for row in elements:
        row["raw_key"] = key_of(row["raw_name"])
        slot = (row["planet"], row["raw_key"])
        if slot in best:
            old = best[slot]
            keep, drop = (row, old) if row["epoch_jd"] > old["epoch_jd"] else (old, row)
            best[slot] = keep
            dropped.append("%s: kept the %s table (%s), dropped %s (%s)" %
                           (row["raw_name"], keep["frame"], keep["ephemeris"], drop["frame"], drop["ephemeris"]))
        else:
            best[slot] = row

    # Join the discovery list (the full list) to the elements.
    fuzzy = []
    unmatched_elements = dict(best)
    records = []
    by_planet_keys = {}
    for slot, row in best.items():
        by_planet_keys.setdefault(slot[0], []).append(slot[1])
    for moon in discovered:
        if moon["planet"] == "Pluto":
            continue
        keys = [key_of(moon["name"])] if moon["name"] else []
        if moon["designation"]:
            keys.append(key_of(moon["designation"]))
        found = next((best[(moon["planet"], k)] for k in keys if (moon["planet"], k) in best), None)
        if found is None and moon["name"]:
            close = difflib.get_close_matches(key_of(moon["name"]),
                                              [k for k in by_planet_keys.get(moon["planet"], [])
                                               if (moon["planet"], k) in unmatched_elements],
                                              n=1, cutoff=FUZZY_CUTOFF)
            if close:
                found = best[(moon["planet"], close[0])]
                fuzzy.append("%s (discovery list) = %s (elements)" % (moon["name"], found["raw_name"]))
        if found is not None:
            unmatched_elements.pop((found["planet"], found["raw_key"]), None)
        records.append((moon, found))
    moon_row = best.get(("Earth", "moon"))
    if moon_row:
        unmatched_elements.pop(("Earth", "moon"), None)
        records.append(({"planet": "Earth", "name": "Moon", "designation": "", "year": "",
                         "discoverer": "Known since antiquity"}, moon_row))
    for slot, row in unmatched_elements.items():
        problems.append("In the elements but not in the discovery list: %s %s" % (row["planet"], row["raw_name"]))

    # Write moons.csv
    today = datetime.date.today().isoformat()
    columns = ["planet_number", "planet", "name", "designation", "jpl_id", "group", "tier", "discovery_year",
               "discoverer", "frame", "epoch_jd", "pole_ra_deg", "pole_dec_deg", "a_km", "e", "omega_deg",
               "mean_anomaly_deg", "inclination_deg", "node_deg", "period_days", "radius_km", "ephemeris",
               "orbit_ok"]
    output = []
    for moon, row in records:
        planet = moon["planet"]
        name = moon["name"] or moon["designation"]
        designation = moon["designation"] or (designation_from_jpl(row["raw_name"]) if row else "") or ""
        if row:
            a = float(row["a"])
            if name == "Triton":
                group = "captured"
            else:
                group = "regular" if a < REGULAR_LIMIT_KM[planet] else "irregular"
        else:
            group = "unknown"          # no orbit yet, so there is nothing to tell regular from irregular by
        rad = radius.get((planet, key_of(name)), "") if name else ""
        output.append({
            "planet_number": PLANETS[planet], "planet": planet, "name": name, "designation": designation,
            "jpl_id": row["jpl_id"] if row else "", "group": group, "tier": "major" if name in MAJOR else "minor",
            "discovery_year": moon["year"], "discoverer": moon["discoverer"],
            "frame": row["frame"] if row else "", "epoch_jd": ("%.2f" % row["epoch_jd"]) if row else "",
            "pole_ra_deg": ("%.6g" % row["pole"][0]) if row else "", "pole_dec_deg": ("%.6g" % row["pole"][1]) if row else "",
            "a_km": plain(row["a"]) if row else "", "e": plain(row["e"]) if row else "",
            "omega_deg": plain(row["w"]) if row else "", "mean_anomaly_deg": plain(row["M"]) if row else "",
            "inclination_deg": plain(row["i"]) if row else "", "node_deg": plain(row["node"]) if row else "",
            "period_days": plain(row["P"]) if row else "", "radius_km": rad,
            "ephemeris": row["ephemeris"] if row else "", "orbit_ok": 1 if row else 0,
            "_row": row})
    output.sort(key=lambda r: (r["planet_number"], 0 if r["orbit_ok"] else 1,
                               float(r["a_km"]) if r["a_km"] else 0.0))
    with open("moons.csv", "w", newline="", encoding="utf-8") as handle:
        handle.write("# Moons of Earth, Mars, Jupiter, Saturn, Uranus and Neptune.\n")
        handle.write("# Orbits: NASA/JPL Solar System Dynamics, Planetary Satellite Mean Elements (ssd.jpl.nasa.gov/sats/elem/sep.html).\n")
        handle.write("# Radii: Planetary Satellite Physical Parameters (ssd.jpl.nasa.gov/sats/phys_par/sep.html).\n")
        handle.write("# Names, years and discoverers: Planetary Satellite Discovery Circumstances (ssd.jpl.nasa.gov/sats/discovery.html).\n")
        handle.write("# Retrieved: %s. Orbital values are copied as JPL prints them, in the frame named in the frame column.\n" % today)
        handle.write("# Pole columns: the ICRF direction (RA, Dec) of the plane the orbit is measured from. Node is measured from where that plane crosses the ICRF equator.\n")
        handle.write("# Mean elements fit a precessing ellipse. JPL says they are not for ephemeris use: they show the shape and tilt of an orbit, not exactly where a moon is tonight.\n")
        handle.write("# group: regular = inside the planet's regular-moon limit; irregular = outside it; captured = Triton; unknown = no orbit yet. tier: major = the round moons. Empty orbit fields: no orbit published yet (orbit_ok 0).\n")
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(output)

    with open("moon_planets.csv", "w", newline="", encoding="utf-8") as handle:
        handle.write("# The planets the moons orbit. GM from the Planetary Satellite Physical Parameters page (JPL). Equatorial radius: IAU 2015 report as on the NASA Planetary Fact Sheet (typed in; check). Spin pole: IAU 2015 (pck00011), Uranus flipped to the pole it turns about.\n")
        handle.write("# Retrieved: %s\n" % today)
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["planet_number", "planet", "gm_km3_s2", "equatorial_radius_km", "spin_pole_ra_deg", "spin_pole_dec_deg"])
        for name, number in PLANETS.items():
            writer.writerow([number, name, planet_gm.get(name, ""), EQUATORIAL_RADIUS_KM[name],
                             round(SPIN_POLE[name][0], 6), round(SPIN_POLE[name][1], 6)])

    # ------------------------------------------------------------ checks
    print("\n== Counts: discovery list vs what was read ==")
    for planet, number in PLANETS.items():
        if planet == "Earth":
            continue
        listed = sum(1 for r in output if r["planet"] == planet)
        withorbit = sum(1 for r in output if r["planet"] == planet and r["orbit_ok"])
        status = "ok" if listed == expected.get(planet) else "MISMATCH"
        print("%-8s page says %-4s read %-4s with an orbit %-4s %s" %
              (planet, expected.get(planet, "?"), listed, withorbit, status))
        if listed != expected.get(planet):
            problems.append("%s: the page says %s moons, %d were read." % (planet, expected.get(planet), listed))
    print("Earth    the Moon, added by hand (the discovery list leaves Earth out)")

    print("\n== Groups (regular / irregular / captured), and irregular moons whose orbit is retrograde (ecliptic i over 90) ==")
    for planet in PLANETS:
        rows = [r for r in output if r["planet"] == planet]
        groups = {g: sum(1 for r in rows if r["group"] == g) for g in ("regular", "irregular", "captured", "unknown")}
        irregular = [r for r in rows if r["group"] == "irregular" and r["orbit_ok"]]
        retro = sum(1 for r in irregular if ecliptic_inclination(r["_row"]) > 90)
        print("%-8s %s   irregular with orbit %d, retrograde %d" % (planet, groups, len(irregular), retro))

    print("\n== Kepler check: period from a and the planet's GM against the period JPL lists (over 5 percent is listed) ==")
    worst = []
    checked = 0
    for r in output:
        if not r["orbit_ok"] or r["planet"] not in planet_gm:
            continue
        a, p = float(r["a_km"]), float(r["period_days"])
        calc = 2 * math.pi * math.sqrt(a ** 3 / float(planet_gm[r["planet"]])) / 86400
        checked += 1
        if abs(calc / p - 1) > 0.05:
            worst.append((abs(calc / p - 1), r["planet"], r["name"], calc, p))
    print("checked %d moons, %d outside 5 percent" % (checked, len(worst)))
    for diff, planet, name, calc, p in sorted(worst, reverse=True)[:12]:
        print("   %-8s %-14s calculated %.4f d, listed %.4f d (%.1f%%)" % (planet, name, calc, p, diff * 100))
    for planet in ("Jupiter", "Saturn", "Uranus", "Neptune", "Earth", "Mars"):
        if planet not in planet_gm:
            problems.append("No GM was read for %s." % planet)

    print("\n== Frame check: regular moons of Uranus against the ecliptic (should be about 97.7) and Triton against Neptune's spin (about 157) ==")
    for r in output:
        if r["orbit_ok"] and ((r["planet"] == "Uranus" and r["name"] in ("Ariel", "Titania", "Miranda", "Puck"))
                              or r["name"] == "Triton"):
            print("   %-8s ecliptic inclination %.1f  angle to the planet's spin %.1f" %
                  (r["name"], ecliptic_inclination(r["_row"]), spin_angle(r["_row"])))

    if fuzzy:
        print("\n== Names that did not match exactly (check these) ==")
        for line in fuzzy:
            print("  ", line)
    if dropped:
        print("\n== Moons in two tables ==")
        for line in dropped:
            print("  ", line)
    if ignored:
        print("\n== Discovery lines that looked like moons but were not read (%d) ==" % len(ignored))
        for line in ignored[:15]:
            print("  ", line[:110])
    if problems:
        print("\n== PROBLEMS ==")
        for line in problems:
            print("  ", line)

    print("\n== First rows of moons.csv ==")
    for r in output[:3] + [x for x in output if x["name"] == "Io"] + [x for x in output if x["name"] == "Pasiphae"]:
        print({k: r[k] for k in columns if r[k] != ""})
    print("\nWrote moons.csv (%d moons) and moon_planets.csv." % len(output))
    print("Send me this whole printout, plus the first 12 lines of moons.csv and the line count of each file.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
