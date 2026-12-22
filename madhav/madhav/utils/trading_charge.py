"""Processing charge of trading material (MAD-247, team, 22 Dec 2026).

"Regarding the trading items markup given below, the ingot rate will be specified in the Blanket
PO, and processing charges must be added at the time of Purchase Receipt. Code key: A = Angle,
40 = Size of angle, MC = Channel."

The team's table (vendor, grade, section, size -> charge per tonne) is the master **Trading
Processing Charge**, one row per rule. ``find_charge(supplier, item_code, date)`` gives the charge,
or none with the reason. Nothing is guessed: an item whose section, size or grade does not read,
or that no rule covers, has no charge.

How an item name reads (``read_item``):
* section and size: "A 50X50X5 ..." equal angle, "UA 45X30X5 ..." unequal angle, "MC 75X40 ..." /
  "ISMC 75X40 ..." channel (its size is the first number);
* grade: MS is E250A, HT is E350A, MS ... COPPER is MS COPPER (checked on the
  November-December 2026 trading receipts: 861 of 916 rates are the order's ingot rate + this charge). HT with another grade number, or HT COPPER, has none.

How a rule's Sizes read (``read_sizes``), parts separated by a comma or "&", as in the team's table:
* ``40 TO 90`` (or 45-50) every equal angle / channel from 40 to 90, any thickness;
* ``100`` that size, any thickness;
* ``45X30`` the unequal angle 45 x 30 (a second number of 20 or more is the other leg);
* ``40X4`` size 40, 4 mm thick (a second number below 20 is the thickness);
* ``45X30X5`` the unequal angle in one thickness.
The more specific part wins: size and thickness over size, size over a range. Among equals the
rule with the latest Valid From wins.
"""

import re

import frappe
from frappe import _
from frappe.utils import flt, getdate

DOCTYPE = "Trading Processing Charge"

ANGLE, CHANNEL = "Angle", "Channel"
E250A, E350A, MS_COPPER = "E250A", "E350A", "MS COPPER"

SECTION_CODES = {"A": ANGLE, "ISA": ANGLE, "UA": ANGLE, "MC": CHANNEL, "ISMC": CHANNEL}
MIN_LEG = 20  # a second number below this is a thickness (mm), else the other leg

NUMBER = r"\d+(?:\.\d+)?"
ITEM_NAME = re.compile(
	rf"^\s*(ISMC|ISA|UA|MC|A)[\s-]*({NUMBER})\s*X\s*({NUMBER})(?:\s*X\s*({NUMBER}))?(?![\d.X])(.*)$", re.I
)
ITEM_RANGE = re.compile(rf"^\s*(ISMC|ISA|UA|MC|A)[\s-]*({NUMBER})\s*(?:TO|-)\s*({NUMBER})(?![\d.X])", re.I)
SIZE_PREFIX = re.compile(r"^(?:ISMC|ISA|MC|UA|A)[\s-]*(?=\d)", re.I)

# how specific a part of a rule's Sizes is
RANGE, SIZE, SIZE_AND_THICKNESS = 1, 2, 3


# ----------------------------------------------------------------------
# Reading names and sizes (no database)
# ----------------------------------------------------------------------

def read_grade(rest):
	"""Grade from what follows the size in the item name; None when it does not read."""
	text = f" {(rest or '').upper()} "
	copper = "COPPER" in text or "COPPAR" in text
	numbers = re.findall(r"\bE\s*-?\s*(\d{3})", text)
	if "ASTM" in text:
		return None
	if re.search(r"\bMS\b", text) and not re.search(r"\bHT\b", text):
		if any(n != "250" for n in numbers):
			return None
		return MS_COPPER if copper else E250A
	if re.search(r"\bHT\b", text) and not re.search(r"\bMS\b", text):
		if copper or any(n != "350" for n in numbers):
			return None
		return E350A
	return None


def read_item(item_name):
	"""{section, size, leg, thickness, grade} of an item name, or None when section and size do
	not read. ``leg`` is the other leg of an unequal angle, None for an equal angle or a channel."""
	match = ITEM_NAME.match(item_name or "")
	if not match:
		return None
	code, first, second, third, rest = match.groups()
	section = SECTION_CODES[code.upper()]
	first, second = flt(first), flt(second)
	if section == ANGLE:
		if second < MIN_LEG or not third:
			return None  # an angle is leg x leg x thickness
		leg = None if first == second else second
		thickness = flt(third)
	else:
		leg, thickness = None, flt(third) or None
	return frappe._dict(section=section, size=first, leg=leg, thickness=thickness, grade=read_grade(rest))


def read_sizes(text):
	"""A rule's Sizes as [{low, high, leg, thickness, rank}]. ValueError names the part that does
	not read."""
	out = []
	for part in re.split(r"[,&;]", (text or "").upper()):
		part = part.strip()
		if not part:
			continue
		token = SIZE_PREFIX.sub("", part)
		between = re.fullmatch(rf"({NUMBER})\s*(?:TO|-)\s*({NUMBER})", token)
		if between:
			low, high = flt(between.group(1)), flt(between.group(2))
			if low < MIN_LEG or high <= low:
				raise ValueError(part)
			out.append(frappe._dict(low=low, high=high, leg=None, thickness=None, rank=RANGE))
			continue
		single = re.fullmatch(rf"({NUMBER})(?:\s*X\s*({NUMBER}))?(?:\s*X\s*({NUMBER}))?(?:\s*MM)?", token)
		if not single or flt(single.group(1)) < MIN_LEG:
			raise ValueError(part)
		size, second, third = (flt(n) if n else None for n in single.groups())
		leg = thickness = None
		if third:
			if second < MIN_LEG:
				raise ValueError(part)
			leg, thickness = (None if second == size else second), third
		elif second and second >= MIN_LEG:
			leg = None if second == size else second
		elif second:
			thickness = second
		out.append(
			frappe._dict(
				low=size, high=size, leg=leg, thickness=thickness,
				rank=SIZE_AND_THICKNESS if thickness else SIZE,
			)
		)
	if not out:
		raise ValueError(text or "")
	return out


def size_rank(text, item):
	"""How specifically a rule's Sizes cover the item: 0 not at all, else RANGE / SIZE /
	SIZE_AND_THICKNESS. An unequal angle is covered only by a part that names its other leg."""
	try:
		parts = read_sizes(text)
	except ValueError:
		return 0
	return max(
		(
			p.rank
			for p in parts
			if p.low <= item.size <= p.high
			and p.leg == item.leg
			and (p.thickness is None or p.thickness == item.thickness)
		),
		default=0,
	)


def choose_rule(rules, item):
	"""(rule, reason) for a read item among one supplier's rules (already valid on the date)."""
	if not item.grade:
		return None, _("the grade does not read from the item name (MS, HT or MS COPPER)")
	same_section = [r for r in rules if r.section == item.section]
	if not same_section:
		return None, _("no charge for {0} from this supplier").format(_(item.section))
	same_grade = [r for r in same_section if r.grade == item.grade]
	if not same_grade:
		return None, _("no charge for {0} {1} from this supplier").format(item.grade, _(item.section))
	ranked = [(size_rank(r.sizes, item), getdate(r.valid_from or "1900-01-01"), r) for r in same_grade]
	ranked = [r for r in ranked if r[0]]
	if not ranked:
		return None, _("size {0} is not in the supplier's charges for {1} {2} ({3})").format(
			size_text(item), item.grade, _(item.section), "; ".join(r.sizes for r in same_grade)
		)
	best = max(r[:2] for r in ranked)
	found = [r[2] for r in ranked if r[:2] == best]
	if len({flt(r.charge) for r in found}) > 1:
		return None, _("two charges fit equally: {0}").format(
			", ".join(f"{r.name} ({flt(r.charge):,.0f})" for r in found)
		)
	return found[0], None


def size_text(item):
	numbers = [item.size]
	if item.section == ANGLE:
		numbers.append(item.leg or item.size)
	if item.thickness:
		numbers.append(item.thickness)
	return "X".join(f"{n:g}" for n in numbers)


# ----------------------------------------------------------------------
# The charge of an item
# ----------------------------------------------------------------------

def supplier_rules(supplier, date=None):
	"""The supplier's enabled rules valid on the date."""
	date = getdate(date)
	rules = frappe.get_all(
		DOCTYPE,
		filters={"supplier": supplier, "disabled": 0},
		fields=["name", "grade", "section", "sizes", "charge", "freight_term", "valid_from"],
		order_by="creation",
	)
	return [r for r in rules if not r.valid_from or getdate(r.valid_from) <= date]


def find_charge(supplier, item_code, date=None, item_name=None):
	"""{charge, rule, grade, section, sizes, freight_term, reason}: the processing charge per tonne
	of an item from a supplier on a date. ``charge`` is None with the ``reason`` when there is none."""
	out = frappe._dict(charge=None, rule=None, reason=None)
	item_name = item_name or frappe.get_cached_value("Item", item_code, "item_name")
	item = read_item(item_name)
	if not item:
		out.reason = _("section and size do not read from the item name {0}").format(item_name)
		return out
	rules = supplier_rules(supplier, date)
	if not rules:
		out.reason = _("the supplier has no Trading Processing Charge valid on this date")
		return out
	rule, out.reason = choose_rule(rules, item)
	if rule:
		out.update(
			charge=flt(rule.charge), rule=rule.name, grade=rule.grade, section=rule.section,
			sizes=rule.sizes, freight_term=rule.freight_term,
		)
	return out


def fits_order_line(order_item_name, item_name):
	"""How well a Blanket Order line's item suits a received item, to propose one: 2 the same
	section with the size on the line, 1 a line for the ingot rate only (another size range: the
	trading team orders "A 40 To 100" for channels too; or an item that is not a section), 0 another size, or a received item that is not a section."""
	item = read_item(item_name)
	if not item:
		return 0
	between = ITEM_RANGE.match(order_item_name or "")
	if between:
		low, high = flt(between.group(2)), flt(between.group(3))
		same = SECTION_CODES[between.group(1).upper()] == item.section and low <= item.size <= high
		return 2 if same else 1
	line = read_item(order_item_name)
	if line:
		return 2 if all(line[k] == item[k] for k in ("section", "size", "leg")) else 0
	return 1
