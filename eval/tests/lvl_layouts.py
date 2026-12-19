"""Build small, symmetric ASAP7 connectivity fixtures in KLayout batch mode."""
import pya


def layout(name, *, left=0, right=90, labels=("A", "B"), order=(0, 1), bridge=False):
    ly = pya.Layout()
    ly.dbu = 0.001
    cell = ly.create_cell("unit")
    top = ly.create_cell("top")

    def box(c, layer, *coords):
        c.shapes(ly.layer(layer, 0)).insert(pya.Box(*coords))

    # The contact spans the dummy poly edge at x=0, V0 at x=40..50,
    # and the transistor gate at x=70..90. Only the latter two must connect.
    box(cell, 11, 40, 0, 120, 30)
    box(cell, 7, 70, -10, 90, 100)
    box(cell, 7, -20, -10, 0, 100)
    box(cell, 16, left, 60, right, 80)
    box(cell, 18, 40, 65, 50, 75)
    box(cell, 19, 35, 60, 55, 110)

    # Two labelled islands have no terminals. Joining them must be visible.
    for x in (0, 80):
        box(cell, 19, x, -80, x + 20, -60)
        cell.shapes(ly.layer(19, 2)).insert(pya.Text("N", x + 10, -70))
    if bridge:
        box(cell, 19, 10, -80, 90, -60)

    for i in order:
        x = i * 200
        top.insert(pya.CellInstArray(cell.cell_index(), pya.Trans(x, 0)))
        box(top, 19, x + 35, 100, x + 55, 150)
        top.shapes(ly.layer(19, 2)).insert(pya.Text(labels[i], x + 45, 130))
    ly.write(name + ".gds")


layout("gold")
layout("reordered", order=(1, 0))
layout("duplicate", labels=("A", "A"))
layout("swapped", labels=("B", "A"))
layout("dummy", left=20)
layout("open", right=60)
layout("joined", bridge=True)
