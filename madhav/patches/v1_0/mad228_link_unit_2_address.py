# Copyright (c) 2026, Finbyz pvt. ltd. and contributors
# For license information, please see license.txt
"""MAD-228 (team feedback 17): Unit 2's place of business.

The team confirmed Unit 2's GSTIN is 03AACCM7698B1ZI (the one on its address,
same as Unit 1). Unit 2 was left out of ``mad228_link_warehouse_addresses``
until then. Its address, the one Unit 2's Delivery Notes use, is linked to the
Unit 2 warehouse group, so ``own_transfer`` knows where Unit 2 is:

* Unit 2 <-> Unit 3 (one site): Material Transfer allowed, like godowns;
* Unit 2 <-> Unit 1 / Rolling Division (same GSTIN): an own transfer;
* Unit 2 <-> Unit 3's godowns at other addresses: refused as between two
  GSTINs (Finance Head may go ahead).
"""

from madhav.patches.v1_0.mad228_link_warehouse_addresses import link

ADDRESS, WAREHOUSE = "Madhav Udyog Pvt Ltd - Unit 2", "Unit 2 - MUPL"


def execute():
	link(ADDRESS, WAREHOUSE)
