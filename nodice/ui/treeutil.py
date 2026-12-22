"""Table helpers: double-click a column's edge to fit it to its contents
(like the old v1.5.0 UI and Excel)."""

import tkinter.font as tkfont

PAD = 24


def _column_left_of(tree, x):
    """The column whose right edge is nearest x (the edge you double-clicked)."""
    cols = list(tree["displaycolumns"])
    if cols == ["#all"]:
        cols = list(tree["columns"])
    if "tree" in str(tree["show"]):
        cols = ["#0"] + cols                # the On switch column comes first
    edge = -int(tree.xview()[0] * sum(int(tree.column(c, "width")) for c in cols))
    best, best_d = None, None
    for c in cols:
        edge += int(tree.column(c, "width"))
        d = abs(edge - x)
        if best_d is None or d < best_d:
            best, best_d = c, d
    return best


def fit_column(tree, col, data_font=None, head_font=None, least=30, most=900, sample=""):
    """Make a column as wide as its heading and its longest value (or `sample`,
    for values that are still to come)."""
    if col == "#0":
        return                              # the switch column keeps its width
    from . import theme
    data_font = data_font or theme.table_font(10)
    head_font = head_font or theme.table_font(10, "bold")
    try:
        df, hf = tkfont.Font(font=data_font), tkfont.Font(font=head_font)
    except Exception:  # noqa: BLE001 - no display font: leave the width alone
        return
    width = hf.measure(str(tree.heading(col, "text"))) + PAD
    if sample:
        width = max(width, df.measure(sample) + PAD)
    idx = list(tree["columns"]).index(col)
    texts = set()
    for iid in tree.get_children():
        vals = tree.item(iid, "values")
        if idx < len(vals):
            texts.add(str(vals[idx]))
    for text in texts:
        width = max(width, df.measure(text) + PAD)
    tree.column(col, width=max(least, min(width, most)))


WIDTHS_KEY = "column_widths"      # settings: {table name: {column: width you chose}}
FIT_MOST = 420                    # a very long comment doesn't get a wider column than this by itself


def _chosen(settings, key):
    table = settings.get(WIDTHS_KEY)
    mine = table.get(key) if isinstance(table, dict) else None
    return {c: w for c, w in mine.items() if isinstance(w, int)} if isinstance(mine, dict) else {}


def _choose(settings, key, chosen):
    table = settings.get(WIDTHS_KEY)
    table = dict(table) if isinstance(table, dict) else {}
    table[key] = chosen
    settings.set(WIDTHS_KEY, table)
    settings.save()


def fit_all(tree, least, settings=None, key="", samples=None):
    """Fit every column to its contents, at least `least[col]` wide. Columns
    you dragged yourself keep that width (see remember_widths)."""
    chosen = _chosen(settings, key) if settings is not None else {}
    for col in tree["columns"]:
        if col in chosen:
            tree.column(col, width=max(30, chosen[col]))
        else:
            fit_column(tree, col, least=least.get(col, 30), most=FIT_MOST, sample=(samples or {}).get(col, ""))


def remember_widths(tree, settings, key):
    """Remember the columns you drag to another width. Double-clicking a
    column's edge fits it again and forgets the width you gave it."""
    before = {}

    def press(event):
        before.clear()
        if tree.identify_region(event.x, event.y) == "separator":
            before.update({c: int(tree.column(c, "width")) for c in tree["columns"]})

    def release(_event):
        moved = {c: int(tree.column(c, "width")) for c, w in before.items() if int(tree.column(c, "width")) != w}
        before.clear()
        if moved:
            _choose(settings, key, dict(_chosen(settings, key), **moved))

    def forget(col):
        before.clear()
        chosen = _chosen(settings, key)
        if chosen.pop(col, None) is not None:
            _choose(settings, key, chosen)

    tree.bind("<Button-1>", press, add="+")
    tree.bind("<ButtonRelease-1>", release, add="+")
    tree.nodice_forget_width = forget


def autohide(scrollbar):
    """Return a scroll callback that hides a grid-managed scrollbar when there's
    nothing to scroll (content fully visible) and shows it otherwise -- the
    minimal "fades away when not needed" look. Pass it as the widget's
    yscrollcommand / xscrollcommand; the scrollbar must already be grid()'d."""
    def _set(first, last):
        try:
            if float(first) <= 0.0 and float(last) >= 1.0:
                scrollbar.grid_remove()
            else:
                scrollbar.grid()
        except Exception:  # noqa: BLE001 - not grid-managed; just move the thumb
            pass
        scrollbar.set(first, last)
    return _set


def enable_autosize(tree, **fonts):
    """Bind double-click on a column separator to fit that column."""
    def on_double(event):
        if tree.identify_region(event.x, event.y) != "separator":
            return None
        col = _column_left_of(tree, event.x)
        if col:
            fit_column(tree, col, **fonts)
            forget = getattr(tree, "nodice_forget_width", None)
            if forget is not None:
                forget(col)
        return "break"
    # Its own bind tag, ahead of the table's: on an edge it "break"s, so the
    # row's double-click (edit / add) doesn't fire too; elsewhere it passes on.
    tag = f"autosize{id(tree)}"
    tree.bind_class(tag, "<Double-Button-1>", on_double)
    tree.bindtags((tag,) + tuple(tree.bindtags()))
