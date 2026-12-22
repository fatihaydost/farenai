"""Tests for the deterministic layout signature used by empty-vs-redesign triage."""

from __future__ import annotations

from faren.agent.layout_signature import (
    LAYOUT_CHANGED_THRESHOLD,
    compute_layout_signature,
    is_redesigned_listing,
    known_layout_share,
)

_CHROME = (
    '<header class="top"><nav class="menu"><ul class="links"><li class="item">'
    '<a class="nav-link">Home</a></li></ul></nav></header>'
)


def _page(main: str) -> str:
    return (
        f'<html><body>{_CHROME}<main class="content"><h1 class="title">Calls</h1>{main}</main>'
        '<footer class="foot"><p class="legal">(c)</p></footer></body></html>'
    )


def _cards(titles: list[str]) -> str:
    items = "".join(
        f'<li class="card"><a class="card-link">{t}</a><span class="date">1</span></li>'
        for t in titles
    )
    return _page(f'<ul class="cards">{items}</ul>')


def _known(baseline: str, current: str) -> float:
    share = known_layout_share(
        compute_layout_signature(current), compute_layout_signature(baseline)
    )
    assert share is not None
    return share


def test_same_template_different_items_is_identical() -> None:
    assert _known(_cards(["A", "B"]), _cards(["C", "D", "E"])) == 1.0


def test_empty_listing_with_no_results_block_stays_above_threshold() -> None:
    empty = _page('<p class="empty">No results</p>')
    assert _known(_cards(["A", "B"]), empty) > LAYOUT_CHANGED_THRESHOLD


def test_cards_to_table_redesign_is_dissimilar() -> None:
    table = (
        '<html><body><div class="shell"><section class="grid"><table class="data"><tbody>'
        '<tr class="row"><td class="name"><a class="t">A</a></td><td class="when">1</td></tr>'
        "</tbody></table></section></div></body></html>"
    )
    assert _known(_cards(["A"]), table) < 0.4


def test_hash_like_classes_are_ignored() -> None:
    a = compute_layout_signature('<html><body><div class="css-1x9a2b"><p>x</p></div></body></html>')
    b = compute_layout_signature('<html><body><div class="css-7fk3qq"><p>x</p></div></body></html>')
    assert a == b


def test_real_class_after_hash_class_is_used() -> None:
    sig = compute_layout_signature('<html><body><div class="css-1x9a2b card">x</div></body></html>')
    assert any(path.endswith("div.card") for path in sig)


def test_root_state_classes_do_not_rename_every_path() -> None:
    page = _cards(["A", "B"])
    scripted = page.replace("<html><body>", '<html class="js"><body class="logged-out">')
    assert _known(page, scripted) == 1.0


def test_pages_with_almost_no_structure_are_not_compared() -> None:
    shell = compute_layout_signature("<html><body><p>x</p></body></html>")
    full = compute_layout_signature(_cards(["A"]))
    assert known_layout_share(shell, full) is None
    assert known_layout_share(full, shell) is None


_NO_RESULTS_BLOCK = (
    '<div class="no-results"><svg class="icon"></svg><h2 class="nr-title">Nothing here</h2>'
    '<p class="nr-text">There are no open calls right now.</p><a class="nr-link">Archive page</a>'
    '<ul class="nr-tips"><li class="tip">Try another keyword</li><li class="tip">Clear filters'
    "</li></ul></div>"
)


def test_rich_no_results_block_is_not_a_redesign() -> None:
    assert not is_redesigned_listing(_page(_NO_RESULTS_BLOCK), _cards(["A", "B"]))


def test_wrapper_class_change_on_an_empty_page_is_not_a_redesign() -> None:
    base = _cards(["A", "B"]).replace("<html><body>", '<html><body><div class="page-listing">')
    empty = _page(_NO_RESULTS_BLOCK).replace("<html><body>", '<html><body><div class="page-empty">')
    assert not is_redesigned_listing(empty, base)


def test_new_layout_with_items_is_a_redesign() -> None:
    rows = "".join(
        f'<tr class="row"><td class="name"><a class="t">Doctoral research grant {i}</a></td></tr>'
        for i in range(5)
    )
    table = f'<html><body><div class="shell"><table class="data">{rows}</table></div></body></html>'
    assert is_redesigned_listing(table, _cards(["A", "B"]), min_items=3)
    assert not is_redesigned_listing(table, _cards(["A", "B"]), min_items=6)
