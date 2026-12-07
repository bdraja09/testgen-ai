from pathlib import Path
from testgen.endpoint_catalog import EndpointCatalog, entity_for_requirement
from testgen.loader import load_requirements

OPENAPI = Path("../spring-petclinic-rest/src/main/resources/openapi.yml")


def test_catalog_filters_real_endpoints_and_expands_request_fields():
    catalog = EndpointCatalog(OPENAPI)
    requirements = {item.requirement_id: item for item in load_requirements("data/exigences_petclinic_brouillon.csv")}
    expected_entities = {"PC-001": "owners", "PC-005": "owners", "PC-008": "pets", "PC-016": "users"}
    for req_id, expected_entity in expected_entities.items():
        entity, endpoints = catalog.for_requirement(requirements[req_id])
        assert entity == expected_entity
        assert endpoints
        assert all(catalog.find(item["method"], item["path"], entity) for item in endpoints)
    owner_post = catalog.find("POST", "/owners", "owners")
    assert owner_post is not None
    assert {"firstName", "lastName", "telephone"}.issubset(owner_post["request_fields"])
    assert {"201", "400"}.issubset(owner_post["responses"])
    assert {"firstName", "lastName", "address", "city", "telephone"} == set(owner_post["required_fields"])
    pet_post = catalog.find("POST", "/owners/{ownerId}/pets", "pets")
    assert pet_post is not None and "birthDate" in pet_post["request_fields"]
    pet_type = pet_post["request_schema"]["properties"]["type"]
    nested_pet_fields = {name for part in pet_type["allOf"] for name in part.get("properties", {})}
    assert {"name", "id"}.issubset(nested_pet_fields)
    user_post = catalog.find("POST", "/users", "users")
    assert user_post is not None and "roles" in user_post["request_fields"]
    role_name = user_post["request_schema"]["properties"]["roles"]["items"]["properties"]["name"]
    assert role_name["pattern"].startswith("^ROLE_")
    assert catalog.find("POST", "/owners/not-in-openapi", "owners") is None


def test_entities_come_from_requirement_source_not_guessed_routes():
    requirements = {item.requirement_id: item for item in load_requirements("data/exigences_petclinic_brouillon.csv")}
    assert entity_for_requirement(requirements["PC-001"]) == "owners"
    assert entity_for_requirement(requirements["PC-008"]) == "pets"
    assert entity_for_requirement(requirements["PC-016"]) == "users"
