"""What the mesh skill tells an agent about BodySlide versions, exporting from Blender and body slots.

Each of these is a mistake that fails without a message: an option an older BodySlide does not know stops the build,
a selected skeleton exports every piece of an outfit, and a slot the plugin does not name leaves the armor invisible.
"""
import re

from conftest import REPO

SKILL = (REPO / "agent/skills/skyrim-nif/SKILL.md").read_text(encoding="utf-8")


def section(heading):
    """The text under a `## heading`, up to the next heading."""
    found = re.search(r"^## " + re.escape(heading) + r".*?\n(.*?)(?=^#{1,2} |\Z)", SKILL, re.M | re.S)
    assert found, "no section " + heading
    return found.group(1)


def example_command():
    """The BodySlide batch build line the skill tells the agent to run."""
    blocks = re.findall(r"^```bash\n(.*?)^```", SKILL, re.M | re.S)
    (command,) = [b.strip() for b in blocks if "--groupbuild" in b]
    return command


def test_the_example_command_works_on_the_oldest_version_named():
    command = example_command()
    assert "--targetdir" in command and "--preset" in command
    for newer in ("--quiet", "--build", "--filter"):
        assert newer not in command


def test_the_version_table_names_each_option():
    rows = [line.split("|")[1:3] for line in section("BodySlide and Outfit Studio").splitlines()
            if line.startswith("|") and "`--" in line]

    def needs(option):
        (version,) = [need for names, need in rows if option in names]
        return version

    for option in ("--groupbuild", "--preset", "--targetdir", "--trimorphs"):
        assert "5.6.3" in needs(option)
    for option in ("--build", "--filter"):
        assert "5.9.0" in needs(option)
    for option in ("--quiet", "--mcp"):
        assert "6.1.0" in needs(option)


def test_the_armature_warning_and_the_check_are_there():
    (paragraph,) = [p for p in SKILL.split("\n\n") if p.startswith("**Exporting some pieces of an outfit")]
    text = " ".join(paragraph.split())
    assert "leave the armature" in text and "every mesh under it is exported" in text
    assert "pynifly.NifFile(path).shapes" in text


def test_body_slots_name_all_three_places():
    text = " ".join(section("Body slots").split())
    for place in ("BSDismemberSkinInstance", "ARMA", "ARMO"):
        assert place in text
    assert "must name the same slots" in text and "invisible" in text
