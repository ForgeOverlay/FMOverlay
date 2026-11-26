"""Validate remote_config.json against the rules Forge Master Companion's parser uses.

Why this exists: the app parses this file TOLERANTLY. A typo'd key, a number
written as a string, a zero, or a short array is not an error in the app, it is
silently ignored and the compiled default is used instead. So a broken edit looks
like it worked, and every player quietly keeps the old value. This check turns
those silent fallbacks into a red cross on the commit.

Errors (exit 1) are things the app would ignore or fall back from.
Warnings are legal but worth a second look (a missing optional key, say).

The schema below mirrors the app's parsers (RemoteConfigManager.parseJson,
FairyConfig, TechBonusOverrides, BugReportConfig, CatalogAdditions). When the app learns a new
field, add it to SCHEMA here in the same change that publishes it, or this check
will flag it as an unknown key.

Usage: python3 validate_remote_config.py remote_config.json
"""

import json
import math
import os
import re
import sys
from urllib.parse import urlparse

RARITIES = ["Common", "Rare", "Epic", "Legendary", "Ultimate", "Mythic"]
# Added by game update 2.12.1; read by app 1.3.5+, optional in the rarity maps.
EXPANSION_RARITIES = ["Heroic", "Infinite", "Eternal"]

# Keys the app reads from maxStats. Move Speed and Attack Range are read too but
# deliberately not published, so their absence is only a warning.
MAX_STATS_KEYS = [
    "Critical Chance", "Critical Damage", "Attack Speed", "Double Chance", "Damage",
    "Skill Damage", "Ranged Damage", "Melee Damage", "Block Chance", "Lifesteal",
    "Health Regen", "Skill Cooldown", "Health", "Reflect Chance",
    "Move Speed", "Attack Range",
]
MAX_STATS_UNPUBLISHED_OK = {"Move Speed", "Attack Range"}

FAIRY_IDS = ["mira", "tira", "lora"]   # built in: numbers only, wiring is compiled
FAIRY_FIELDS = ["ratePerLevel", "sourceStep", "cap"]
# App 1.3.3+: a NEW fairy id carries its full definition. FairyConfig.newFairies
# skips anything incomplete, so every rule below is an error, not a warning.
FAIRY_NEW_REQUIRED = ["name", "sourceStat", "targetStat"] + FAIRY_FIELDS
FAIRY_NEW_OPTIONAL = ["targetOnlyFromFairy"]
# FairyModel.Fairy.KNOWN_STATS: the stats the app's scanners parse.
FAIRY_STATS = [
    "Critical Chance", "Critical Damage", "Attack Speed", "Double Chance", "Damage",
    "Skill Damage", "Ranged Damage", "Melee Damage", "Block Chance", "Lifesteal",
    "Health Regen", "Skill Cooldown", "Health", "Move Speed", "Reflect Chance",
]
FAIRY_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")

TECH_TIERS = 5          # TechBonusCatalog.TIERS
SKILL_MAX_LEVEL = 100   # SkillCombatData.MAX_LEVEL


class Report:
    def __init__(self, text):
        self.errors = []
        self.warnings = []
        self.lines = text.splitlines()

    def _line_of(self, path):
        # Best effort: the line where the last named key in the path first appears.
        keys = re.findall(r'"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*)', path)
        names = [a or b for a, b in keys if (a or b)]
        if not names:
            return None
        needle = '"%s"' % names[-1]
        for i, line in enumerate(self.lines, start=1):
            if needle in line:
                return i
        return None

    def error(self, path, msg):
        self.errors.append((path, msg, self._line_of(path)))

    def warn(self, path, msg):
        self.warnings.append((path, msg, self._line_of(path)))


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_number(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


def describe(v):
    if isinstance(v, str):
        return 'the text "%s"' % v
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    return json.dumps(v)


def positive_int(r, path, v):
    if not is_int(v) or v <= 0:
        r.error(path, "must be a whole number above 0, got %s" % describe(v))


def positive_number(r, path, v):
    if not is_number(v) or v <= 0:
        r.error(path, "must be a number above 0, got %s" % describe(v))


def non_negative_number(r, path, v):
    if not is_number(v) or v < 0:
        r.error(path, "must be a number, 0 or more, got %s" % describe(v))


def expect_object(r, path, v):
    if not isinstance(v, dict):
        r.error(path, "must be an object { ... }, got %s" % describe(v))
        return False
    return True


def unknown_keys(r, path, obj, allowed):
    for k in obj:
        if k not in allowed:
            r.error('%s."%s"' % (path, k),
                    "unknown key, the app ignores it (typo? allowed: %s)" % ", ".join(allowed))


# ---- per-field checks ---------------------------------------------------------

def check_rarity_map(r, path, v):
    # App 1.3.5 also reads Heroic / Infinite / Eternal (game update 2.12.1). They are
    # optional: apps before 1.3.5 ignore them, and 1.3.5 falls back to its compiled
    # default per key, so only the original six are required.
    if not expect_object(r, path, v):
        return
    unknown_keys(r, path, v, RARITIES + EXPANSION_RARITIES)
    for rarity in RARITIES:
        if rarity not in v:
            r.error('%s."%s"' % (path, rarity), "missing, the app would use its compiled default")
        else:
            positive_int(r, '%s."%s"' % (path, rarity), v[rarity])
    for rarity in EXPANSION_RARITIES:
        if rarity in v:
            positive_int(r, '%s."%s"' % (path, rarity), v[rarity])


def check_max_stats(r, path, v):
    if not expect_object(r, path, v):
        return
    unknown_keys(r, path, v, MAX_STATS_KEYS)
    for key in MAX_STATS_KEYS:
        if key in v:
            positive_number(r, '%s."%s"' % (path, key), v[key])
        elif key not in MAX_STATS_UNPUBLISHED_OK:
            r.warn('%s."%s"' % (path, key), "missing, the app will use its compiled default")


def check_announcement(r, path, v):
    if not expect_object(r, path, v):
        return
    unknown_keys(r, path, v, ["id", "title", "body", "minVersionCode", "maxVersionCode"])
    # Optional inclusive versionCode bounds (AnnouncementConfig.parse), 0 = no bound.
    # The app turns a bad value into "no bound", which silently widens the audience.
    bounds = {}
    for name in ("minVersionCode", "maxVersionCode"):
        if name in v:
            bound = v[name]
            if not is_int(bound) or bound < 0:
                r.error("%s.%s" % (path, name),
                        "must be a whole number, 0 or more, got %s" % describe(bound))
            else:
                bounds[name] = bound
    lo, hi = bounds.get("minVersionCode", 0), bounds.get("maxVersionCode", 0)
    if lo > 0 and hi > 0 and lo > hi:
        r.error(path, "minVersionCode %d is above maxVersionCode %d, so no install will "
                      "ever show this popup" % (lo, hi))
    if lo > 0:
        r.warn(path + ".minVersionCode",
               "installs older than 1.3.2 (versionCode 132) ignore version bounds and "
               "will still show this popup")
    ann_id = v.get("id", 0)
    if not is_int(ann_id) or ann_id < 0:
        r.error(path + ".id", "must be a whole number, 0 or more, got %s" % describe(ann_id))
        return
    title, body = v.get("title", ""), v.get("body", "")
    for name, text in (("title", title), ("body", body)):
        if not isinstance(text, str):
            r.error("%s.%s" % (path, name), "must be text in quotes, got %s" % describe(text))
    if ann_id > 0 and (not isinstance(title, str) or not title.strip()
                       or not isinstance(body, str) or not body.strip()):
        r.error(path, "id is %d but title or body is blank, so the popup will never show" % ann_id)


def check_new_fairy(r, fpath, fid, fv):
    """A fairy added by config (app 1.3.3+). Older apps ignore it."""
    if not FAIRY_ID_RE.match(fid):
        r.error(fpath, "a new fairy id must be lowercase letters, digits or _")
    if not expect_object(r, fpath, fv):
        return
    unknown_keys(r, fpath, fv, FAIRY_NEW_REQUIRED + FAIRY_NEW_OPTIONAL)
    for field in FAIRY_NEW_REQUIRED:
        if field not in fv:
            r.error("%s.%s" % (fpath, field), "required for a new fairy, the app skips it without")
    name = fv.get("name")
    if "name" in fv and (not isinstance(name, str) or not name.strip()):
        r.error(fpath + ".name", "must be a non-empty string")
    for field in ("sourceStat", "targetStat"):
        if field in fv and fv[field] not in FAIRY_STATS:
            r.error("%s.%s" % (fpath, field),
                    "%s is not a stat the app reads; one of %s" % (describe(fv[field]), ", ".join(FAIRY_STATS)))
    if fv.get("sourceStat") is not None and fv.get("sourceStat") == fv.get("targetStat"):
        r.error(fpath, "sourceStat and targetStat must differ")
    for field in FAIRY_FIELDS:
        if field in fv:
            positive_number(r, "%s.%s" % (fpath, field), fv[field])
    if "targetOnlyFromFairy" in fv and not isinstance(fv["targetOnlyFromFairy"], bool):
        r.error(fpath + ".targetOnlyFromFairy", "must be true or false")


def check_fairies(r, path, v):
    if not expect_object(r, path, v):
        return
    for fid, fv in v.items():
        fpath = "%s.%s" % (path, fid)
        if fid not in FAIRY_IDS:
            check_new_fairy(r, fpath, fid, fv)
            continue
        if not expect_object(r, fpath, fv):
            continue
        unknown_keys(r, fpath, fv, FAIRY_FIELDS)
        for field in FAIRY_FIELDS:
            if field in fv:
                positive_number(r, "%s.%s" % (fpath, field), fv[field])
            else:
                r.warn("%s.%s" % (fpath, field), "missing, the app will use its compiled default")


def check_tech_overrides(r, path, v):
    if not expect_object(r, path, v):
        return
    allowed = ["tierSteps", "subLevelsPerTier", "popupText", "aliases"]
    for line_id, lv in v.items():
        lpath = "%s.%s" % (path, line_id)
        if not expect_object(r, lpath, lv):
            continue
        unknown_keys(r, lpath, lv, allowed)
        if "tierSteps" in lv:
            steps = lv["tierSteps"]
            if not isinstance(steps, list) or len(steps) != TECH_TIERS:
                r.error(lpath + ".tierSteps",
                        "must be a list of exactly %d whole numbers, the app ignores anything else" % TECH_TIERS)
            else:
                for i, s in enumerate(steps):
                    positive_int(r, "%s.tierSteps[%d]" % (lpath, i), s)
        if "subLevelsPerTier" in lv:
            positive_int(r, lpath + ".subLevelsPerTier", lv["subLevelsPerTier"])
        if "popupText" in lv and (not isinstance(lv["popupText"], str) or not lv["popupText"].strip()):
            r.error(lpath + ".popupText", "must be non-blank text, got %s" % describe(lv["popupText"]))
        if "aliases" in lv:
            al = lv["aliases"]
            if not isinstance(al, list) or not all(isinstance(a, str) and a.strip() for a in al):
                r.error(lpath + ".aliases", "must be a list of non-blank texts")
    if v:
        r.warn(path, "line ids can't be checked here (the catalog lives in the app); "
                     "an unknown id is ignored by the app, so double-check the spelling")


def check_skill_overrides(r, path, v):
    if not expect_object(r, path, v):
        return
    numbers = ["cooldown", "activeDuration", "hitCount", "hitInterval", "hitDelay"]
    arrays = ["damagePerLevel", "healthPerLevel"]
    allowed = numbers + arrays + ["libraryValueIsPerHit"]
    for skill_id, sv in v.items():
        spath = "%s.%s" % (path, skill_id)
        if not expect_object(r, spath, sv):
            continue
        unknown_keys(r, spath, sv, allowed)
        for n in numbers:
            if n in sv:
                non_negative_number(r, "%s.%s" % (spath, n), sv[n])
        if "libraryValueIsPerHit" in sv and not isinstance(sv["libraryValueIsPerHit"], bool):
            r.error(spath + ".libraryValueIsPerHit", "must be true or false without quotes")
        for a in arrays:
            if a in sv:
                arr = sv[a]
                if (not isinstance(arr, list) or len(arr) != SKILL_MAX_LEVEL
                        or not all(is_number(x) for x in arr)):
                    r.error("%s.%s" % (spath, a),
                            "must be a list of exactly %d numbers, the app ignores anything else" % SKILL_MAX_LEVEL)
    if v:
        r.warn(path, "skill ids can't be checked here (the list lives in the app); "
                     "an unknown id is ignored by the app, so double-check the spelling")


def check_bug_report(r, path, v):
    if not expect_object(r, path, v):
        return
    unknown_keys(r, path, v, ["enabled", "formUrl"])
    if "enabled" in v and not isinstance(v["enabled"], bool):
        r.error(path + ".enabled", "must be true or false without quotes, got %s" % describe(v["enabled"]))
    if "formUrl" in v:
        url = v["formUrl"]
        ok = False
        if isinstance(url, str) and url == url.strip():
            parsed = urlparse(url)
            ok = parsed.scheme == "https" and bool(parsed.netloc) and " " not in url
        if not ok:
            r.error(path + ".formUrl", "must be a full https:// link, got %s" % describe(url))


def check_botski_relay_url(r, path, v):
    # Mirrors BotskiRelayProtocol.parseRelayUrl in the app (1.3.4): anything but a plain
    # https base URL hides the feature without a word, so it is an error here. "" is
    # allowed and means "no relay": the Send to Botski buttons stay hidden.
    if v == "":
        return
    ok = False
    if isinstance(v, str) and v == v.strip():
        parsed = urlparse(v)
        ok = (parsed.scheme == "https" and bool(parsed.netloc) and " " not in v
              and not parsed.query and not parsed.fragment)
    if not ok:
        r.error(path, "must be a full https:// base URL with no ? or #, or \"\", got %s" % describe(v))


def check_botski_key_pins(r, path, v):
    # Mirrors RemoteConfigManager in the app (1.3.4): the Botski public keys the app
    # accepts, each a lowercase hex SHA-256 (BotskiRelayProtocol.keyPin). [] means no
    # check. The app keeps a mistyped pin as written, so it matches no key and EVERY
    # link and send is refused: any entry that is not 64 lowercase hex is an error.
    if not isinstance(v, list):
        r.error(path, "must be an array [ ... ] of pins, or [], got %s" % describe(v))
        return
    for i, pin in enumerate(v):
        if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
            r.error("%s[%d]" % (path, i),
                    "must be 64 lowercase hex characters, got %s" % describe(pin))
    if len(set(map(str, v))) != len(v):
        r.error(path, "has the same pin twice")


def check_onevcian_publishable_key(r, path, v):
    # Mirrors RemoteConfigManager in the app (1.3.4): the site's PUBLIC apikey (it ships
    # in 1vcian's own web page), not a secret. Blank or containing whitespace hides the
    # Send profile feature without a word. "" is allowed and means "off".
    if v == "":
        return
    if not isinstance(v, str) or not v or any(c.isspace() for c in v):
        r.error(path, "must be the publishable key with no spaces, or \"\", got %s" % describe(v))


def check_onevcian_site_url(r, path, v):
    # Mirrors RemoteConfigManager in the app (1.3.4): the page "Open the site" opens. A
    # query is fine here (the preview needs ?debug=1). Anything not https falls back to
    # the app's default without a word, so it is an error.
    ok = False
    if isinstance(v, str) and v == v.strip():
        parsed = urlparse(v)
        ok = parsed.scheme == "https" and bool(parsed.netloc) and " " not in v
    if not ok:
        r.error(path, "must be a full https:// link, got %s" % describe(v))


def check_forge(r, path, v):
    # Mirrors ForgeConfig.parse in the app. The scalars fall back one at a time, but
    # the levels table is taken whole or not at all: one bad row and the app keeps its
    # compiled table without a word, so every fault in it is an error here.
    if not expect_object(r, path, v):
        return
    unknown_keys(r, path, v, ["gemSkipPerSecond", "ascendCost", "levels"])
    if "gemSkipPerSecond" in v:
        positive_number(r, path + ".gemSkipPerSecond", v["gemSkipPerSecond"])
    if "ascendCost" in v:
        positive_int(r, path + ".ascendCost", v["ascendCost"])
    if "levels" not in v:
        return
    levels = v["levels"]
    lpath = path + ".levels"
    if not isinstance(levels, list) or not levels:
        r.error(lpath, "must be a non-empty array [ ... ], got %s" % describe(levels))
        return
    for i, row in enumerate(levels):
        rpath = "%s[%d]" % (lpath, i)
        if not expect_object(r, rpath, row):
            continue
        unknown_keys(r, rpath, row, ["level", "cost", "nodes", "seconds"])
        expected = i + 2
        if row.get("level") != expected:
            r.error(rpath + ".level", "must be %d (levels run up from 2 with no gaps), got %s"
                    % (expected, describe(row.get("level"))))
        for field in ("cost", "nodes", "seconds"):
            if field not in row:
                r.error("%s.%s" % (rpath, field), "missing, the app would drop the whole table")
            else:
                positive_int(r, "%s.%s" % (rpath, field), row[field])


# ---- catalogAdditions (app 1.3.5) ----------------------------------------------
#
# Pets, mounts, items and skills for the Heroic / Infinite / Eternal expansion, published
# as each is confirmed. Mirrors CatalogAdditions.parse in the app: every bad entry is
# dropped ON ITS OWN with only a log line, so a typo silently leaves that pet or skill
# "not supported yet" for every player. Hence errors here, not warnings.

CATALOG_RARITIES = RARITIES + ["Heroic", "Infinite", "Eternal"]
EXPANSION_TIERS = {"Heroic", "Infinite", "Eternal"}
# ItemData.tiers by age index (0..12) and CatalogAdditions.ITEM_TYPES (the middle
# number of an item id).
ITEM_AGES = ["Primitive", "Medieval", "Early-Modern", "Modern", "Space", "Interstellar",
             "Multiverse", "Quantum", "Underworld", "Divine", "Heroic", "Infinite", "Eternal"]
ITEM_TYPES = ["Helmet", "Armour", "Gloves", "Necklace", "Ring", "Weapon", "Shoes", "Belt"]
# SkillDatabase.BUILT_IN_SKILLS: the app refuses a published skill with one of these ids.
BUILT_IN_SKILL_IDS = {
    "Meat", "Arrows", "Shout", "Berserk", "CannonBarrage", "Shuriken", "Thorns", "Buff",
    "RainOfArrows", "Morale", "Meteorite", "Bomb", "Worm", "Stampede", "Lightning",
    "HigherMorale", "StrafeRun", "Drone",
}
CATALOG_MAX_NAME = 40
SKILL_ID_RE = re.compile(r"^[A-Za-z]{3,40}$")
MIN_PHRASE_LETTERS = 10


def catalog_name(r, path, v):
    if not isinstance(v, str) or not v.strip() or len(v.strip()) > CATALOG_MAX_NAME:
        r.error(path, "must be a name of 1 to %d characters, got %s" % (CATALOG_MAX_NAME, describe(v)))
        return None
    return v.strip()


def catalog_rarity(r, path, v):
    match = next((x for x in CATALOG_RARITIES if isinstance(v, str) and x.lower() == v.strip().lower()), None)
    if match is None:
        r.error(path, "must be one of %s, got %s" % (", ".join(CATALOG_RARITIES), describe(v)))
    elif match != v:
        r.warn(path, 'the app accepts it, but write it as "%s"' % match)
    return match


def check_catalog_creatures(r, path, v):
    if not isinstance(v, list):
        r.error(path, "must be an array [ ... ], got %s" % describe(v))
        return
    names, ids = set(), set()
    for i, e in enumerate(v):
        epath = "%s[%d]" % (path, i)
        if not expect_object(r, epath, e):
            continue
        unknown_keys(r, epath, e, ["rarity", "id", "name"])
        rarity = catalog_rarity(r, epath + ".rarity", e.get("rarity"))
        cid = e.get("id")
        if not is_int(cid) or cid < 0:
            r.error(epath + ".id", "must be the game's id, a whole number 0 or more, got %s" % describe(cid))
            cid = None
        name = catalog_name(r, epath + ".name", e.get("name"))
        if rarity and rarity not in EXPANSION_TIERS:
            r.warn(epath, "%s is compiled into the app; it refuses an entry whose name or id "
                          "it already has, so double-check this is genuinely new" % rarity)
        if name and name.lower() in names:
            r.error(epath + ".name", "%s is listed twice; the app drops the second" % describe(name))
        if rarity and cid is not None and (rarity, cid) in ids:
            r.error(epath + ".id", "%s %d is listed twice; the app drops the second" % (rarity, cid))
        if name:
            names.add(name.lower())
        if rarity and cid is not None:
            ids.add((rarity, cid))


def check_catalog_items(r, path, v):
    if not isinstance(v, list):
        r.error(path, "must be an array [ ... ], got %s" % describe(v))
        return
    seen_ids, seen_names = set(), set()
    for i, e in enumerate(v):
        epath = "%s[%d]" % (path, i)
        if not expect_object(r, epath, e):
            continue
        unknown_keys(r, epath, e, ["age", "type", "idx", "name"])
        age, idx = e.get("age"), e.get("idx")
        if not is_int(age) or not 0 <= age < len(ITEM_AGES):
            r.error(epath + ".age", "must be 0 to %d (10 Heroic, 11 Infinite, 12 Eternal), got %s"
                    % (len(ITEM_AGES) - 1, describe(age)))
            age = None
        elif age < 10:
            r.warn(epath + ".age", "%s gear is compiled into the app; it refuses an id or name "
                                   "it already has" % ITEM_AGES[age])
        itype = next((t for t in ITEM_TYPES if isinstance(e.get("type"), str)
                      and t.lower() == e["type"].lower()), None)
        if itype is None:
            r.error(epath + ".type", "must be one of %s, got %s" % (", ".join(ITEM_TYPES), describe(e.get("type"))))
        if not is_int(idx) or idx < 0:
            r.error(epath + ".idx", "must be the game's Idx, a whole number 0 or more, got %s" % describe(idx))
            idx = None
        name = catalog_name(r, epath + ".name", e.get("name"))
        if age is None or itype is None or idx is None:
            continue
        item_id = "%d_%d_%d" % (age, ITEM_TYPES.index(itype), idx)
        if item_id in seen_ids:
            r.error(epath, "item %s is listed twice; the app drops the second" % item_id)
        if name and (age, name.lower()) in seen_names:
            r.error(epath + ".name", "%s is listed twice in %s; the app drops the second"
                    % (describe(name), ITEM_AGES[age]))
        seen_ids.add(item_id)
        if name:
            seen_names.add((age, name.lower()))


def check_catalog_level_array(r, path, v):
    """Returns "empty" (absent or []), "ok" (100 finite numbers 0 or more) or "bad"."""
    if v is None or v == []:
        return "empty"
    if (not isinstance(v, list) or len(v) != SKILL_MAX_LEVEL
            or not all(is_number(x) and x >= 0 for x in v)):
        r.error(path, "must be [] or exactly %d numbers 0 or more; the app drops the whole skill otherwise"
                % SKILL_MAX_LEVEL)
        return "bad"
    return "ok"


def check_catalog_skills(r, path, v):
    if not isinstance(v, list):
        r.error(path, "must be an array [ ... ], got %s" % describe(v))
        return
    seen = set()
    allowed = ["id", "name", "rarity", "description", "cooldown", "activeDuration", "isBuff",
               "hitCount", "hitInterval", "hitDelay", "perHit", "damagePerLevel", "healthPerLevel"]
    for i, e in enumerate(v):
        epath = "%s[%d]" % (path, i)
        if not expect_object(r, epath, e):
            continue
        unknown_keys(r, epath, e, allowed)
        sid = e.get("id")
        if not isinstance(sid, str) or not SKILL_ID_RE.match(sid):
            r.error(epath + ".id", "must be the game's skill type, 3 to 40 letters, got %s" % describe(sid))
        elif sid.lower() in {s.lower() for s in BUILT_IN_SKILL_IDS}:
            r.error(epath + ".id", "%s is compiled into the app; it refuses a published copy" % sid)
        elif sid.lower() in seen:
            r.error(epath + ".id", "%s is listed twice; the app drops the second" % sid)
        else:
            seen.add(sid.lower())
        catalog_name(r, epath + ".name", e.get("name"))
        catalog_rarity(r, epath + ".rarity", e.get("rarity"))
        if "cooldown" not in e:
            r.error(epath + ".cooldown", "required; the app drops the skill without it")
        else:
            positive_number(r, epath + ".cooldown", e["cooldown"])
        if "hitCount" not in e:
            r.error(epath + ".hitCount", "required; the app drops the skill without it")
        else:
            positive_number(r, epath + ".hitCount", e["hitCount"])
        for n in ("activeDuration", "hitInterval", "hitDelay"):
            if n in e:
                non_negative_number(r, "%s.%s" % (epath, n), e[n])
        for b in ("isBuff", "perHit"):
            if b in e and not isinstance(e[b], bool):
                r.error("%s.%s" % (epath, b), "must be true or false without quotes")
        dmg = check_catalog_level_array(r, epath + ".damagePerLevel", e.get("damagePerLevel"))
        hp = check_catalog_level_array(r, epath + ".healthPerLevel", e.get("healthPerLevel"))
        if dmg == "empty" and hp == "empty":
            r.error(epath, "needs damagePerLevel or healthPerLevel; the app drops a skill with neither")
        desc = e.get("description")
        letters = sum(c.isalpha() for c in desc) if isinstance(desc, str) else 0
        if desc is not None and not isinstance(desc, str):
            r.error(epath + ".description", "must be text, got %s" % describe(desc))
        elif letters < MIN_PHRASE_LETTERS:
            r.warn(epath + ".description", "no phrase of %d+ letters, so the skill can only be "
                                           "recognised by its title (the stylised font OCRs badly)"
                   % MIN_PHRASE_LETTERS)


def check_catalog_additions(r, path, v):
    if not expect_object(r, path, v):
        return
    unknown_keys(r, path, v, ["pets", "mounts", "items", "skills"])
    if "pets" in v:
        check_catalog_creatures(r, path + ".pets", v["pets"])
    if "mounts" in v:
        check_catalog_creatures(r, path + ".mounts", v["mounts"])
    if "items" in v:
        check_catalog_items(r, path + ".items", v["items"])
    if "skills" in v:
        check_catalog_skills(r, path + ".skills", v["skills"])
    r.warn(path, "only app 1.3.5 (versionCode 135) and later read this; older installs ignore it")


SCHEMA = {
    "version": positive_int,
    "announcement": check_announcement,
    "skillWarPoints": check_rarity_map,
    "mountWarPoints": check_rarity_map,
    "eggHatchWarPoints": check_rarity_map,
    "mergePetWarPoints": positive_int,
    "mergeMountWarPoints": positive_int,
    "maxStats": check_max_stats,
    "eggSummonCost": positive_int,
    "skillMaxCost": positive_int,
    "mountSummonBaseCost": positive_int,
    "baseCritMultiplier": positive_number,
    "pvpHpMultiplier": positive_number,
    "rangedHeadStartSeconds": positive_number,
    "pvpTimeLimitSeconds": positive_number,
    "fairies": check_fairies,
    "fairyMaxLevel": positive_int,
    "techBonusOverrides": check_tech_overrides,
    "skill_combat_overrides": check_skill_overrides,
    "bugReport": check_bug_report,
    "botskiRelayUrl": check_botski_relay_url,
    "botskiKeyPins": check_botski_key_pins,
    # 1vcian profile push (1.3.4). The API base uses the relay's check: the app parses
    # both with BotskiRelayProtocol.parseRelayUrl.
    "oneVcianApiBase": check_botski_relay_url,
    "oneVcianPublishableKey": check_onevcian_publishable_key,
    "oneVcianSiteUrl": check_onevcian_site_url,
    "forge": check_forge,
    # Expansion content (1.3.5), see check_catalog_additions.
    "catalogAdditions": check_catalog_additions,
}
OPTIONAL_TOP_LEVEL = {"announcement", "techBonusOverrides", "skill_combat_overrides", "botskiRelayUrl",
                      "botskiKeyPins",
                      "oneVcianApiBase", "oneVcianPublishableKey", "oneVcianSiteUrl",
                      "catalogAdditions"}


def reject_duplicates(pairs):
    seen = {}
    for k, v in pairs:
        if k in seen:
            raise ValueError('the key "%s" appears twice in the same object; '
                             "only the last one would count" % k)
        seen[k] = v
    return seen


def validate(text):
    r = Report(text)
    try:
        data = json.loads(text, object_pairs_hook=reject_duplicates)
    except json.JSONDecodeError as e:
        r.errors.append(("(file)", "not valid JSON: %s (line %d, column %d). "
                         "Common causes: a missing or extra comma, or a missing quote"
                         % (e.msg, e.lineno, e.colno), e.lineno))
        return r
    except ValueError as e:
        r.errors.append(("(file)", str(e), None))
        return r
    if not isinstance(data, dict):
        r.errors.append(("(file)", "the whole file must be one object { ... }", 1))
        return r
    unknown_keys(r, "(top level)", data, list(SCHEMA))
    for key, check in SCHEMA.items():
        if key in data:
            check(r, key, data[key])
        elif key not in OPTIONAL_TOP_LEVEL:
            r.warn(key, "missing, the app will use its compiled default")
    return r


def main():
    if len(sys.argv) != 2:
        print("usage: validate_remote_config.py remote_config.json")
        return 2
    path = sys.argv[1]
    with open(path, "rb") as f:
        raw = f.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        print("::error file=%s::not UTF-8 text: %s" % (path, e))
        return 1
    if text.startswith("﻿"):
        text = text[1:]

    r = validate(text)
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"

    def emit(kind, items):
        for p, msg, line in items:
            if in_actions:
                loc = "file=%s" % path + (",line=%d" % line if line else "")
                print("::%s %s,title=%s::%s" % (kind, loc, p, msg))
            else:
                print("%s  %s%s: %s" % (kind.upper(), p, " (line %d)" % line if line else "", msg))

    emit("error", r.errors)
    emit("warning", r.warnings)
    verdict = ("FAILED: %d error(s), %d warning(s)" % (len(r.errors), len(r.warnings))
               if r.errors else "OK: no errors, %d warning(s)" % len(r.warnings))
    print(verdict)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## remote_config.json\n\n**%s**\n\n" % verdict)
            for kind, items in (("Error", r.errors), ("Warning", r.warnings)):
                for p, msg, line in items:
                    f.write("- %s `%s`%s: %s\n" % (kind, p, " (line %d)" % line if line else "", msg))
    return 1 if r.errors else 0


if __name__ == "__main__":
    sys.exit(main())
