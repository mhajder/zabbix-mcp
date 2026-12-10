"""
Zabbix MCP Server Items Tools
"""

from typing import Annotated
from typing import Any

from fastmcp import Context
from pydantic import Field

from zabbix_mcp.models import ZabbixConfig
from zabbix_mcp.tools.errors import fail
from zabbix_mcp.tools.pagination import fetch_page
from zabbix_mcp.tools.pagination import fetch_total
from zabbix_mcp.zabbix_client import ZabbixClient


def register_items_tools(mcp, config: ZabbixConfig):
    """Register Zabbix items tools with the MCP server"""

    @mcp.tool(
        tags={"zabbix", "item", "read-only"},
        annotations={
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
        },
    )
    async def item_get(
        ctx: Context,
        itemids: Annotated[list[str] | None, Field(default=None)] = None,
        hostids: Annotated[list[str] | None, Field(default=None)] = None,
        groupids: Annotated[list[str] | None, Field(default=None)] = None,
        templateids: Annotated[list[str] | None, Field(default=None)] = None,
        search: Annotated[dict[str, str] | None, Field(default=None)] = None,
        filter_params: Annotated[dict[str, Any] | None, Field(default=None)] = None,
        item_name_contains: Annotated[
            str | None,
            Field(
                default=None,
                description="Shortcut to search for items by name (constructs search={'name': item_name_contains}).",
            ),
        ] = None,
        item_key_contains: Annotated[
            str | None,
            Field(
                default=None,
                description="Shortcut to search for items by key (constructs search={'key_': item_key_contains}).",
            ),
        ] = None,
        webitems: Annotated[
            bool,
            Field(
                default=False,
                description="If true, also return web scenario items (webitems=true), which Zabbix leaves out by default.",
            ),
        ] = False,
        output: Annotated[str | list[str], Field(default="extend")] = "extend",
        limit: Annotated[
            int,
            Field(
                default=100,
                description="Maximum number of results to return. Default is 100.",
                ge=1,
            ),
        ] = 100,
        offset: Annotated[
            int,
            Field(
                default=0,
                description="Number of matching records to skip. Use with 'limit' to page through results; check 'has_more' and 'total' in the response.",
                ge=0,
            ),
        ] = 0,
        select_hosts: Annotated[
            bool,
            Field(
                default=False,
                description="If true, include the hosts each item belongs to in the response (selectHosts=extend).",
            ),
        ] = False,
        select_tags: Annotated[
            bool,
            Field(
                default=False,
                description="If true, include the tags for each item in the response (selectTags=extend).",
            ),
        ] = False,
        select_triggers: Annotated[
            bool,
            Field(
                default=False,
                description="If true, include the triggers for each item in the response (selectTriggers=extend).",
            ),
        ] = False,
        sortfield: Annotated[
            str,
            Field(
                default="itemid",
                description="Field to sort by. A deterministic sort is required for paging to be consistent.",
            ),
        ] = "itemid",
        sortorder: Annotated[
            str,
            Field(default="ASC", description="Sort direction - 'ASC' or 'DESC'."),
        ] = "ASC",
        count_output: Annotated[
            bool,
            Field(
                default=False,
                description="If true, returns only the count of matched objects as an integer.",
            ),
        ] = False,
    ) -> dict:
        """
        Get items (metrics) from Zabbix.

        Items are the data sources in Zabbix - they define what metrics are collected and how
        (protocol, interval, etc.). Each item produces a stream of values over time.

        Args:
            itemids: List of item IDs to get. Omit to return all items; an empty list matches none.
            hostids: List of host IDs to get items from. Filters items by host. An empty list matches none.
            groupids: List of group IDs to get items from hosts in those groups. An empty list matches none.
            templateids: List of template IDs to get items from those templates. An empty list matches none.
            search: Dictionary with search criteria like {'name': 'CPU'} for substring matching.
            filter_params: Additional filter parameters for advanced filtering.
            item_name_contains: Shortcut to search for items by name (adds to 'search').
            item_key_contains: Shortcut to search for items by key (adds to 'search').
            webitems: If true, also return the items of web scenarios (keys such as
                     web.test.fail or web.page.rspcode), e.g. to read their history.
            limit: Maximum number of results to return (default 100). Set higher for more results.
            offset: Number of matching records to skip, for paging.
            select_hosts: If true, include the hosts each item belongs to.
            select_tags: If true, include the tags for each item.
            select_triggers: If true, include the triggers associated with each item.

        Returns:
            dict: Contains 'items' list with item objects, 'count' of results returned,
                  'total' matching records, the applied 'limit' and 'offset', and
                  'has_more' indicating whether further pages exist.
                  Each item includes:
                  - itemid: Unique item ID
                  - name: Item name (e.g., 'CPU load average')
                  - key_: Item key (e.g., 'system.cpu.load')
                  - type: Collection method (0=Zabbix agent, 2=trapper, 7=Zabbix agent (active), 20=SNMP agent, 22=Browser, 24=Telemetry query (Zabbix 8.0+), etc.)
                  - value_type: Data type (0=numeric float, 1=character, 2=log, 3=numeric unsigned, 4=text, 5=binary, 6=JSON (Zabbix 8.0+))
                  - status: 0=enabled, 1=disabled
                  - delay: Collection interval, e.g. '1m' (0 for trapper and dependent items)

        Note: Use item_create to add new metrics to monitor, item_delete to remove them.
        """
        try:
            await ctx.info("Retrieving items...")
            # Sorting is kept out of 'filters' because Zabbix rejects
            # countOutput combined with sortfield.
            sort: dict[str, Any] = {"sortfield": sortfield, "sortorder": sortorder}
            filters: dict[str, Any] = {}
            shape: dict[str, Any] = {"output": output}
            if itemids is not None:
                filters["itemids"] = itemids
            if hostids is not None:
                filters["hostids"] = hostids
            if groupids is not None:
                filters["groupids"] = groupids
            if templateids is not None:
                filters["templateids"] = templateids
            if webitems:
                filters["webitems"] = True
            _search = dict(search) if search is not None else {}
            if item_name_contains is not None:
                _search["name"] = item_name_contains
            if item_key_contains is not None:
                _search["key_"] = item_key_contains
            if _search:
                filters["search"] = _search
            if filter_params:
                filters["filter"] = dict(filter_params)
            if select_hosts:
                shape["selectHosts"] = "extend"
            if select_tags:
                shape["selectTags"] = "extend"
            if select_triggers:
                shape["selectTriggers"] = "extend"

            async with ZabbixClient(config) as api:
                if count_output:
                    return {"total": await fetch_total(api.item, filters)}

                rows, total = await fetch_page(
                    api.item,
                    filters=filters,
                    shape=shape,
                    sort=sort,
                    id_field="itemid",
                    limit=limit,
                    offset=offset,
                )
                return {
                    "items": rows,
                    "count": len(rows),
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "has_more": offset + len(rows) < total,
                }
        except Exception as e:
            await fail(ctx, "Error retrieving items", e)

    @mcp.tool(
        tags={"zabbix", "item"},
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
        },
    )
    async def item_create(
        ctx: Context,
        name: Annotated[str, Field(description="Item name.")],
        key_: Annotated[str, Field(description="Item key.")],
        hostid: Annotated[str, Field(description="Host ID.")],
        type_: Annotated[
            int, Field(description="Item type (0=Zabbix agent, 2=trapper, etc.).")
        ],
        value_type: Annotated[
            int,
            Field(
                description="Value type (0=float, 1=char, 2=log, 3=unsigned, 4=text, 6=JSON on Zabbix 8.0+)."
            ),
        ],
        delay: Annotated[
            str,
            Field(
                default="1m",
                description="Update interval. Must be '0' for trapper (2) and dependent (18) items.",
            ),
        ] = "1m",
        interfaceid: Annotated[
            str | None,
            Field(
                default=None,
                description="Host interface to poll through. Required for Zabbix agent (0), SNMP agent (20), SNMP trap (17), IPMI (12) and JMX (16) items on a host.",
            ),
        ] = None,
        units: Annotated[str | None, Field(default=None)] = None,
        description: Annotated[str | None, Field(default=None)] = None,
    ) -> dict:
        """
        Create a new item in Zabbix.

        Items define what data is collected from a host. Each item specifies the metric name,
        how to collect it (agent, SNMP, etc.), what interval to use, and what data type to store.

        Args:
            name: Item name displayed in Zabbix UI. Example: 'CPU load average', 'Memory usage'.
            key_: Unique item key that identifies the metric. Example: 'system.cpu.load', 'vm.memory.size'.
                  Zabbix agent item keys follow specific naming conventions.
            hostid: ID of the host this item belongs to. Get from host_get.
            type_: Collection method:
                   - 0 = Zabbix agent (most common)
                   - 2 = Zabbix trapper (values pushed with zabbix_sender)
                   - 3 = Simple check
                   - 5 = Zabbix internal
                   - 7 = Zabbix agent (active)
                   - 10 = External check
                   - 11 = Database monitor
                   - 12 = IPMI agent
                   - 13 = SSH agent
                   - 14 = TELNET agent
                   - 15 = Calculated
                   - 16 = JMX agent
                   - 17 = SNMP trap
                   - 18 = Dependent item
                   - 19 = HTTP agent
                   - 20 = SNMP agent
                   - 21 = Script
                   Telemetry query items (24, Zabbix 8.0+) need a 'query' this tool does
                   not set; create them with configuration_import instead.
            value_type: Data type of collected values:
                        - 0 = Numeric (float)
                        - 1 = Character string
                        - 2 = Log
                        - 3 = Numeric (unsigned)
                        - 4 = Text
                        - 6 = JSON (Zabbix 8.0+)
            delay: Collection interval. Default '1m'. Use time suffixes like '30s', '5m', '1h'.
                   Must be '0' for trapper (type 2) and dependent (type 18) items, which are
                   pushed rather than polled - Zabbix rejects any other value for them.
            interfaceid: ID of the host interface to collect through. Zabbix requires it for
                   Zabbix agent, SNMP agent, SNMP trap, IPMI and JMX items belonging to a
                   host; find it with host_get(select_interfaces=True). Leave unset for
                   trapper, dependent, calculated, internal and script items.
            units: Optional units for the values like 'bytes', 'CPU%', 'rpm'.
            description: Optional item description explaining its purpose.

        Returns:
            dict: Contains 'itemids' list with newly created item ID(s) and 'success' flag.

        Note: The item key_ must match what the data source (agent, SNMP, etc.) can provide.
              After creation, configure triggers to alert on this item's values.
        """
        try:
            await ctx.info(f"Creating item '{name}'...")
            params: dict[str, Any] = {
                "name": name,
                "key_": key_,
                "hostid": hostid,
                "type": type_,
                "value_type": value_type,
                "delay": delay,
            }
            if interfaceid:
                params["interfaceid"] = interfaceid
            if units:
                params["units"] = units
            if description:
                params["description"] = description

            async with ZabbixClient(config) as api:
                result = await api.item.create(**params)
                return {"itemids": result.get("itemids", []), "success": True}
        except Exception as e:
            await fail(ctx, "Error creating item", e)

    @mcp.tool(
        tags={"zabbix", "item"},
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
        },
    )
    async def item_update(
        ctx: Context,
        itemid: Annotated[str, Field(description="ID of the item to update.")],
        name: Annotated[str | None, Field(default=None)] = None,
        delay: Annotated[str | None, Field(default=None)] = None,
        units: Annotated[str | None, Field(default=None)] = None,
        description: Annotated[str | None, Field(default=None)] = None,
        status: Annotated[
            int | None,
            Field(default=None, description="0=enabled, 1=disabled."),
        ] = None,
    ) -> dict:
        """
        Update an existing item in Zabbix.

        Modifies properties of an existing monitoring item. You can change the name,
        collection interval, units, or status. Only specify the fields you want to change.

        Args:
            itemid: ID of the item to update (required). Find it with item_get.
            name: New item name.
            delay: New collection interval (e.g., '30s', '5m', '1h').
            units: New units for the values.
            description: New description.
            status: New status: 0=enabled (monitored), 1=disabled (not monitored).

        Returns:
            dict: Contains 'itemids' list with updated item IDs and 'success' flag.
        """
        try:
            await ctx.info(f"Updating item {itemid}...")
            params: dict[str, Any] = {"itemid": itemid}
            if name is not None:
                params["name"] = name
            if delay is not None:
                params["delay"] = delay
            if units is not None:
                params["units"] = units
            if description is not None:
                params["description"] = description
            if status is not None:
                params["status"] = status

            async with ZabbixClient(config) as api:
                result = await api.item.update(**params)
                return {"itemids": result.get("itemids", []), "success": True}
        except Exception as e:
            await fail(ctx, "Error updating item", e)

    @mcp.tool(
        tags={"zabbix", "item"},
        annotations={
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
        },
    )
    async def item_delete(
        ctx: Context,
        itemids: Annotated[
            list[str],
            Field(description="Item IDs to delete.", min_length=1),
        ],
    ) -> dict:
        """
        Delete items from Zabbix.

        Permanently removes one or more items from monitoring. The item's historical data is
        typically removed as part of cleanup, though this depends on Zabbix configuration.

        Args:
            itemids: List of item IDs to delete. Find them with item_get.

        Returns:
            dict: Contains 'itemids' list with deleted item IDs and 'success' flag.

        Warning: Deleting an item removes all its historical data and associated triggers.
                 Consider disabling the item first to test impact before permanent deletion.
        """
        try:
            await ctx.info(f"Deleting items: {itemids}...")
            async with ZabbixClient(config) as api:
                result = await api.item.delete(*itemids)
                return {"itemids": result.get("itemids", []), "success": True}
        except Exception as e:
            await fail(ctx, "Error deleting items", e)

    ##########################
    # Trigger Tools
    ##########################

    @mcp.tool(
        tags={"zabbix", "itemprototype", "read-only"},
        annotations={
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
        },
    )
    async def itemprototype_get(
        ctx: Context,
        itemids: Annotated[list[str] | None, Field(default=None)] = None,
        hostids: Annotated[list[str] | None, Field(default=None)] = None,
        discoveryids: Annotated[list[str] | None, Field(default=None)] = None,
        search: Annotated[dict[str, str] | None, Field(default=None)] = None,
        filter_params: Annotated[dict[str, Any] | None, Field(default=None)] = None,
        output: Annotated[str | list[str], Field(default="extend")] = "extend",
        limit: Annotated[
            int,
            Field(
                default=100,
                description="Maximum number of results to return. Default is 100.",
                ge=1,
            ),
        ] = 100,
        offset: Annotated[
            int,
            Field(
                default=0,
                description="Number of matching records to skip. Use with 'limit' to page through results; check 'has_more' and 'total' in the response.",
                ge=0,
            ),
        ] = 0,
        sortfield: Annotated[
            str,
            Field(
                default="itemid",
                description="Field to sort by. A deterministic sort is required for paging to be consistent.",
            ),
        ] = "itemid",
        sortorder: Annotated[
            str,
            Field(default="ASC", description="Sort direction - 'ASC' or 'DESC'."),
        ] = "ASC",
        count_output: Annotated[
            bool,
            Field(
                default=False,
                description="If true, returns only the count of matched objects as an integer.",
            ),
        ] = False,
    ) -> dict:
        """
        Get item prototypes from Zabbix.

        Item prototypes are template items created by discovery rules that generate actual items
        dynamically based on discovered entities.

        Args:
            itemids: List of item prototype IDs to get. An empty list matches none.
            hostids: List of host IDs to get item prototypes from. An empty list matches none.
            discoveryids: List of discovery rule IDs to get prototypes from. An empty list matches none.
            search: Dictionary with search criteria like {'name': 'CPU'}.
            filter_params: Additional filter parameters for advanced filtering.
            limit: Maximum number of results to return (default 100). Set higher for more results.
            offset: Number of matching records to skip, for paging.

        Returns:
            dict: Contains 'itemprototypes' list with item prototype objects, 'count',
                  'total' matching records, the applied 'limit' and 'offset', and
                  'has_more' indicating whether further pages exist.
                  Each prototype includes:
                  - itemid: Item prototype ID
                  - name: Item prototype name
                  - key_: Item prototype key
                  - type: Data collection method

        Note: Item prototypes create items dynamically. Use discovery rules to manage them.
        """
        try:
            await ctx.info("Retrieving item prototypes...")
            # Sorting is kept out of 'filters' because Zabbix rejects
            # countOutput combined with sortfield.
            sort: dict[str, Any] = {"sortfield": sortfield, "sortorder": sortorder}
            filters: dict[str, Any] = {}
            shape: dict[str, Any] = {"output": output}
            if itemids is not None:
                filters["itemids"] = itemids
            if hostids is not None:
                filters["hostids"] = hostids
            if discoveryids is not None:
                filters["discoveryids"] = discoveryids
            if search:
                filters["search"] = search
            if filter_params:
                filters["filter"] = filter_params

            async with ZabbixClient(config) as api:
                if count_output:
                    return {"total": await fetch_total(api.itemprototype, filters)}

                rows, total = await fetch_page(
                    api.itemprototype,
                    filters=filters,
                    shape=shape,
                    sort=sort,
                    id_field="itemid",
                    limit=limit,
                    offset=offset,
                )
                return {
                    "itemprototypes": rows,
                    "count": len(rows),
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "has_more": offset + len(rows) < total,
                }
        except Exception as e:
            await fail(ctx, "Error retrieving item prototypes", e)
