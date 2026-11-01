"""The demo questions, as MCP tool calls. Used by the tests and to build the demo transcript."""

TREES = "20b0f47ee4ed421d90b78d91fc220c3e"
HYDRANTS = "487caa7b670c4f8b95e77e338dc621fc"
SPORTS_FIELDS = "9016985e1ce54c63858a8570742e1c5b"
WILDLIFE_GARDENS = "4bfd2201cc114ef4be910a3352454169"
BUS_STOPS = "33521d6003a641c58e2e24ce5c4a9f02"

CALLS = [
    ("What open data does Guelph publish about trees?", "search_datasets", {"query": "trees", "limit": 5}),
    ("What's in the Trees dataset?", "describe_dataset", {"dataset_id": TREES}),
    ("Who owns Guelph's mapped trees?", "count_by_category", {"dataset_id": TREES, "field": "OWNER", "top": 10}),
    ("What do we know about each hydrant?", "describe_dataset", {"dataset_id": HYDRANTS}),
    ("How are fire hydrants spread across the wards?", "count_by_ward", {"dataset_id": HYDRANTS}),
    ("How many bus stops does each ward have?", "count_by_ward", {"dataset_id": BUS_STOPS}),
    ("What kinds of sports fields does the city have?", "count_by_category", {"dataset_id": SPORTS_FIELDS, "field": "Type", "top": 10}),
    (
        "Which sports fields have lights?",
        "query_dataset",
        {"dataset_id": SPORTS_FIELDS, "where": "Lights = 'Yes'", "fields": "FieldName,Type,Surface1,Lights", "limit": 10, "order_by": "FieldName"},
    ),
    ("Can I map the wildlife gardens?", "describe_dataset", {"dataset_id": WILDLIFE_GARDENS}),
    ("How have police calls for service changed over the years?", "police_calls_summary", {"group_by": "year"}),
    (
        "What were the most common police call types in 2025?",
        "police_calls_summary",
        {"group_by": "call_type", "year_from": 2025, "year_to": 2025, "top": 10},
    ),
    (
        "When do noise complaints peak?",
        "police_calls_summary",
        {"group_by": "month_of_year", "call_type_contains": "NOISE"},
    ),
]
