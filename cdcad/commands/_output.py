"""Shared options for commands exporting one model."""


def add_output(parser, required=True):
    parser.add_argument("-o", "--output", required=required)
    parser.add_argument("--force", action="store_true", help="Replace an existing output")
    parser.add_argument("--allow-open", action="store_true", help="Permit export without positive-volume validation")


def add_units(parser):
    from ..units import unit_name

    parser.add_argument("--units", type=unit_name, metavar="UNIT", default="mm",
                        help="Unit of plain numbers: um, mm, cm, dm, m, km, mil, in, ft, yd, pt or pc (default mm)")


def add_report_units(parser):
    from ..units import unit_name

    parser.add_argument("--units", type=unit_name, metavar="UNIT", default="mm",
                        help="Unit of the numbers you type and of the report (default mm; files stay in mm)")
