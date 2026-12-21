"""Duplicate removal, merging, same-event grouping and confirmation rules (pure logic)."""
from .models import TIER_PRIORITY
from .utils import normalize_url, similar

# Which entry to keep when two sources share one URL: non-signal sources win.
_URL_RANK = {"official": 0, "media": 1, "persian": 2, "world": 3, "signal": 4}


def merge_into(keeper, other):
    """Add the sources and image of `other` to `keeper` (no duplicate URLs)."""
    keeper.alias_urls = sorted(keeper.all_urls() | other.all_urls())
    for new in other.sources:
        key = normalize_url(new.get("url") or new.get("post_url"))
        for index, old in enumerate(keeper.sources):
            if normalize_url(old.get("url") or old.get("post_url")) == key:
                if _URL_RANK.get(new.get("tier"), 9) < _URL_RANK.get(old.get("tier"), 9):
                    keeper.sources[index] = new
                break
        else:
            keeper.sources.append(new)
    if not keeper.image_url:
        keeper.image_url = other.image_url


def same_story(first, second, threshold):
    if first.all_urls() & second.all_urls():
        return True
    if similar(first.title, second.title, threshold):
        return True
    return bool(first.title_fa and second.title_fa and similar(first.title_fa, second.title_fa, threshold))


def analysis_order(items):
    """Tier priority first, then newest."""
    newest_first = sorted(items, key=lambda i: i.published, reverse=True)
    return sorted(newest_first, key=lambda i: TIER_PRIORITY.get(i.tier, 9))


def merge_duplicates(items, threshold):
    """Merge same-URL or near-identical items. The best tier is kept."""
    kept = []
    for item in analysis_order(items):
        for keeper in kept:
            if same_story(keeper, item, threshold):
                merge_into(keeper, item)
                break
        else:
            kept.append(item)
    return kept


def was_recently_published(item, recent, threshold):
    for record in recent:
        for old in (record.get("title", ""), record.get("title_fa", "")):
            if not old:
                continue
            if similar(item.title, old, threshold) or (item.title_fa and similar(item.title_fa, old, threshold)):
                return True
    return False


def apply_groups(items, groups):
    """Union-find over groups of item numbers (1-based). Returns lists of items."""
    parent = list(range(len(items)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, list):
            continue
        members = []
        for value in group:
            text = str(value).strip()
            if text.isdigit() and 1 <= int(text) <= len(items):
                members.append(int(text) - 1)
        for other in members[1:]:
            parent[find(other)] = find(members[0])
    clusters = {}
    for index, item in enumerate(items):
        clusters.setdefault(find(index), []).append(item)
    return list(clusters.values())


def merge_cluster(cluster):
    """Keep the highest tier item (ties: importance, number of sources) and merge the rest into it."""
    ordered = sorted(cluster, key=lambda i: (i.tier_rank(), -i.importance, -len(i.sources)))
    keeper = ordered[0]
    for other in ordered[1:]:
        merge_into(keeper, other)
    return keeper


def is_confirmed(item, thresholds):
    """Decide whether a merged item has enough support to be published."""
    if item.topic not in thresholds["per_topic"] or item.importance < thresholds["per_topic"][item.topic]:
        return False
    real = [s for s in item.sources if s.get("type") != "telegram"]
    independent = {s.get("name") for s in real}
    if item.topic in ("iran_internet", "world_major"):
        return len(independent) >= 2
    tiers = {s.get("tier") for s in item.sources}
    if tiers & {"official", "media", "persian"}:
        return True
    if "signal" in tiers:
        if "world" in tiers:
            return True
        return item.importance >= 8 and any(s.get("tier") == "signal" for s in real)
    return False  # world-tier sources only count for world_major
