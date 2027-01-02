import check_patches_clean_apply as check


def test_recipes_of_one_repository_are_checked_together(tmp_path):
    recipes = []
    for name, url in [("a", "https://x/one.git"), ("b", "https://x/two.git"), ("c", "https://x/One")]:
        recipe = tmp_path / name / "recipe.yaml"
        source = {"git": url, "tag": name}
        check.write_minimal_recipe(recipe, {"name": name}, source if name == "a" else [source])
        recipes.append(recipe)

    a, b, c = recipes
    assert check.group_by_source(recipes) == [[a, c], [b]]
    assert check.group_by_source(recipes, by_tag=True) == [[a], [b], [c]]


def test_github_tags_are_fetched_as_archives():
    source = {"git": "https://github.com/o/r.git", "tag": "release/x/1", "target_directory": "d", "patches": ["p"]}
    url = "https://github.com/o/r/archive/refs/tags/release/x/1.tar.gz"
    assert check.archive_sources([source]) == [{"url": url, "target_directory": "d", "patches": ["p"]}]
    assert check.archive_sources([source, {"git": "https://gitlab.com/o/r.git", "tag": "1"}]) is None
