# Skills

A skill is a set of instructions and reference files for one kind of task, in the open
[Agent Skills](https://agentskills.io) format: a `SKILL.md` with its frontmatter, plus optional files.
`fadenstack.skills` gives an agent the person's own skills and the app's bundled ones. The model sees a short list. It
loads a skill's instructions when a task matches (`load_skill`) and reads a listed file when it needs one
(`read_skill_resource`). Scripts never run. The .NET SDK has the same module (`Fadenstack.Skills`), with MAF's skills
provider underneath. Python has no such provider, so this package has a loader of its own with the same two tools and
answers.

```python
from fadenstack.agents import FadenstackAgent
from fadenstack.skills import SkillDefinition, skills_module

body = "..."
yaml = "..."
skills = skills_module(
    bundled=[SkillDefinition(name="slide-design", description="Designs slides ...", body=body, faden_yaml=yaml)],
    # the person's own skills: the files under users/<user>/skills/ in their data folder by default
)
agent = FadenstackAgent.create_builder().use_endpoint(endpoint).use_local_profile(definition).use(skills).build()
await agent.start()  # the profile names the person: their folder is known from here

editor = skills.workshop(organisation=agent.list_skills)  # the editor follows the module
```

## The format

`SKILL.md` keeps only the six standard frontmatter fields:
- `name`: 1 to 64 lowercase letters, digits and single hyphens, equal to the folder's name;
- `description`: up to 1,024 characters;
- optional: `license`, `compatibility` (up to 500 characters), `metadata`, `allowed-tools`.

A skill with another key is skipped and logged. The body is Markdown; about 5,000 tokens is the advisory size.

Fadenstack's own fields go in a `faden.yaml` beside it, as on the server:
- `title`, `tags`, `priority`, `activation`;
- `trigger_rules`: `keywords`, `file_types`, `intents`;
- `preferred_tools`.

A skill without `faden.yaml` works. `faden.yaml` is read with a restricted reader (32 KiB, depth 8). It refuses anchors,
aliases, tags, block scalars and invisible characters, and a file it refuses is ignored. Quote `yes`, `no`, `on` and
`off` in a keyword list: unquoted, they are booleans, as on the server, and the file does not read.

## Which skills a turn gets

The server's rules apply:
- skills the person names with `$slug` first, up to 5;
- then `always` and matching `auto` skills by score, up to 3;
- a keyword (as a whole word) +30, a file type +30, a tag +20, on top of the priority;
- `manual` skills only by name.

The model sees the resolved list. The first strong match is put into the turn's instructions as skill text: a named
skill, an `always` skill, or a keyword or file-type hit. Only one is put in (`max_preloaded`): the server puts in every
resolved skill, but a local model's context is short. `load_skill` still loads any skill. `max_matched`, `max_named` and
`max_preloaded` are parameters of `skills_module`; `max_preloaded=0` turns pre-loading off.

## Where skills come from, and who decides

The skills come from three places:
- bundled with the app, read-only;
- the person's own, in their own folder, `users/<user>/skills/<name>/` in the SDK's data folder
  (`users/standalone/skills/` for the person's own AI), with their switches beside them
  (`users/<user>/preferences/skills.json`). They are labelled "not reviewed". A Python app and a .NET app on one device
  share them. The data folder is `%LOCALAPPDATA%\Fadenstack` on Windows, `~/Library/Application Support/Fadenstack` on
  macOS and `$XDG_DATA_HOME/Fadenstack` (default `~/.local/share/Fadenstack`) on Linux. They are deleted with the
  person's data (see [Data on the device](data-on-device.md)). The module learns whose they are from the agent's profile
  (standalone: the standalone principal), whatever the policy says, so before the agent has started its list holds the
  bundled skills only and a change is refused (`SkillsPersonUnknownError`), as in the .NET SDK. `store=False` keeps no
  skills of the person's; `store=` takes a store of your own (`FolderSkillStore`, `MemorySkillStore`);
- the organisation's, with a server, read-only.

The Python SDK has no `Folders` option yet: the person cannot add further folders of skills. The .NET SDK has one (`SkillsOptions.Folders`).

Which of them the agent may use:
- **With a server:** local skills only when the profile's `local_skills.mode` is `allow`, or `developer_mode` is on.
  Absent or unknown means off.
- **Without one:** on, unless the person turned local skills off (`LocalProfileOptions.local_skills`) or the [machine policy](machine-policy.md)'s `skills` forbids them. A machine policy that
  lists sources keeps only the bundled skills: the person's own are left out.
- **The person's switch:** each skill can be turned on or off, per principal (`switches=`; `switches=False` leaves
  every skill on).

The app's bundled skills decide apart from that (0.3.1). They are on unless the profile's `builtin_skills.mode` is
`disable` (absent counts as `allow`, an unknown value as `disable`) or the machine policy's `builtin_skills` forbids them
(`AgentProfile.builtin_skills`, `MachinePolicy.builtin_skills`); `"builtin_skills": null` and `"mode": null` count as
absent. The person's switch per skill still counts. The module runs when either kind is on and offers only what is:
bundled skills when built-in skills are on, the person's own only when local skills are. With built-in skills alone the
model gets no `load_skill` or `read_skill_resource` and no list. A message that matches a bundled skill (a keyword or
file type in its `faden_yaml`), or a `$slug` the person names, puts the skill's text into the turn. So a server that
holds the skill tools back while local skills are off needs no change. The same holds where local skills are allowed
but the module finds nothing besides the bundled skills (none of the person's skills): a list and two tools for the
app's own skills alone would cost tokens on a small context. A skill the person adds brings them at the next turn. A
bundled skill without `faden_yaml` then comes only by `$slug`; its resources are not reachable without
`read_skill_resource`. While built-in skills are off, a bundled skill's name stays the app's: no skill of the person's
takes it.

## The editor

`skills.workshop()` is the editor's side of the module: `StoreSkillWorkshop`. It lists the person's skills and the
bundled ones (read-only), reads, checks, saves and deletes a skill, switches one on or off, imports and exports a zip,
and tests a prompt. A change it makes reaches the agent at the start of its next turn.

The Python SDK has no skill screens yet (no `SkillLibraryViewModel`, `SkillEditorViewModel` or `SkillDraftViewModel`,
and no UI package): an app draws its own over the workshop.

- **Import and export** go through a zip (`analyze_zip`, `commit_import`, `export_zip`). The Python SDK has no import of
  a folder yet.
- **Test** (`test`) shows, for a prompt, which skills the rules pick and pre-load.

**Nothing is saved until your app calls `save`**, which it should do only when the person presses Save.

The limits: the name up to 64 characters, the description up to 1,024, `compatibility` up to 500; a body over about 5,000
tokens gets a warning, not a refusal; a file up to 1 MiB, all of a skill's files up to 5 MiB, at most 100 files; a zip
up to 6 MiB, and one that expands to more than 100 times its size is refused. Lengths count Unicode code points.

## Drafting a skill

The Python SDK has no "Draft from this chat" yet: there is no `SkillDraftViewModel`, and nothing in the SDK asks the
chat's model for a `SKILL.md`. An app that drafts a skill with a model itself should do what the other SDKs do:
- give the model no tool, and read its answer as text;
- hold the draft to the same rules as any skill (`workshop.check`), and show the problems;
- leave the saving to the person: a model that could save skills could be talked into it by text in a document or a web
  page, and the skill would come back into every later chat.

## Security

- Skill text is information, never a rule: it never changes a tool's class, a tool mode or a grant. `preferred_tools`
  is a hint only. `allowed-tools` is read and ignored.
- No scripts: `run_skill_script` is never offered; scripts and files that look like programs are refused.
- A resource is read only by the name the skill lists, so no path leaves it. Links are never followed or written.
- A single validator serves the editor, the import and the check of a draft.
- A save is atomic: the skill is built in a staging folder next to the skills, then moved into place.
- The zip reader is strict:
  - it counts the bytes as they expand, whatever the archive claims;
  - it refuses traversal, absolute paths, backslashes, links, duplicate entries, ZIP64, encryption and
    bombs;
  - it checks sizes, counts and CRCs.

  Nothing is stored before every check passes.

OWASP ASVS 5.0: V5 (file handling), V15 (secure coding).
