import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path


API = "https://api.nexusmods.com/v3"
GRAPHQL = "https://api.nexusmods.com/v2/graphql"


def required(name):
	value = os.environ.get(name, "").strip()
	if not value:
		raise ValueError(f"{name} is required")
	return value


def nexus(path):
	request = urllib.request.Request(
		API + path,
		headers={"apikey": required("NEXUS_API_KEY"), "User-Agent": "OcbNexusRelease7D2D"},
	)
	try:
		with urllib.request.urlopen(request, timeout=30) as response:
			return json.load(response)
	except urllib.error.HTTPError as error:
		raise RuntimeError(f"Nexus request {path} failed with HTTP {error.code}") from None
	except urllib.error.URLError as error:
		raise RuntimeError(f"Nexus request {path} failed: {error.reason}") from None


def file_description(mod, file_id, version, allow_missing=False):
	query = """query ($game: ID!, $mod: ID!) {
		modFiles(gameId: $game, modId: $mod) {
			fileId groupId description
		}
	}"""
	body = json.dumps({"query": query, "variables": {
		"game": mod["game_id"], "mod": mod["game_scoped_id"],
	}}).encode("utf-8")
	request = urllib.request.Request(
		GRAPHQL, data=body, headers={
			"Content-Type": "application/json",
			"User-Agent": "Mozilla/5.0 OcbNexusRelease7D2D",
		},
	)
	try:
		with urllib.request.urlopen(request, timeout=30) as response:
			result = json.load(response)
	except urllib.error.HTTPError as error:
		raise RuntimeError(f"Nexus file description request failed with HTTP {error.code}") from None
	except urllib.error.URLError as error:
		raise RuntimeError(f"Nexus file description request failed: {error.reason}") from None
	if result.get("errors"):
		raise RuntimeError("Nexus could not retrieve the file description")
	files = result["data"]["modFiles"]
	matches = [item for item in files if str(item["groupId"]) == file_id
			   and str(item["fileId"]) == str(version["game_scoped_id"])]
	if not matches and allow_missing:
		return None
	if len(matches) != 1 or not isinstance(matches[0]["description"], str):
		raise ValueError("Could not uniquely retrieve the Nexus file description")
	description = re.sub(r"(?i)(?:\r?\n[ \t]*)?<br\s*/?>", "\n", matches[0]["description"])
	if re.search(r"<[^>]+>", description):
		raise ValueError("Nexus file description contains unsupported HTML")
	return html.unescape(description).strip()


def updated_description(description, game_version, old_version):
	if not game_version:
		return description
	if not re.fullmatch(r"V[0-9]+(?:\.[0-9]+)*", game_version):
		raise ValueError("Game version must be in the form V3.4")
	pattern = r"(?m)^This version is for 7D2D ([^\n]+)$"
	matches = list(re.finditer(pattern, description))
	if len(matches) != 1:
		raise ValueError("Expected one current 7D2D compatibility line in the Nexus description; use a description override")
	match = matches[0]
	previous = match.group(1).strip()
	if previous.casefold() == game_version.casefold():
		return description
	replacement = f"This version is for 7D2D {game_version}\nFor 7D2D {previous} use mod version {old_version}"
	return description[:match.start()] + replacement + description[match.end():]


def ids():
	mod_id = required("NEXUS_MOD_ID")
	file_id = required("NEXUS_FILE_ID")
	if not re.fullmatch(r"[0-9]+", mod_id) or not re.fullmatch(r"[0-9]+", file_id):
		raise ValueError("Nexus mod and file IDs must be numeric")
	return mod_id, file_id


def file_category():
	category = os.environ.get("NEXUS_CATEGORY", "").strip() or "main"
	if category not in ("main", "optional"):
		raise ValueError("Nexus file category must be main or optional")
	return category


def changelog_for(mod_id, version):
	page = 1
	while True:
		result = nexus(f"/mods/{mod_id}/changelogs?page={page}&page_size=100")
		for entry in result["data"]:
			if entry["version"] == version:
				return entry["entries"]
		if page * result["meta"]["page_size"] >= result["meta"]["total_count"]:
			return None
		page += 1


def changelog_from_readme(readme, version):
	matches = re.findall(
		rf"(?m)^### Version {re.escape(version)}[ \t]*$\n(.*?)(?=^#{{1,3}} |\Z)",
		readme.replace("\r\n", "\n"),
		flags=re.DOTALL,
	)
	if len(matches) != 1:
		raise ValueError(f"Expected exactly one README changelog for version {version}")
	text = matches[0].strip()
	if not text:
		raise ValueError("Release changelog is empty")
	text = re.sub(r"(?m)^[ \t]*[-*] ", "", text)
	if len(text) > 65535:
		raise ValueError("Release changelog exceeds the Nexus limit")
	return text


def mod_info(data):
	root = ET.fromstring(data)
	name = root.find("Name")
	version = root.find("Version")
	if name is None or version is None or not name.get("value") or not version.get("value"):
		raise ValueError("ModInfo.xml must specify Name and Version")
	return name.get("value"), version.get("value")


def output(name, value):
	delimiter = "EOF_" + uuid.uuid4().hex
	with open(required("GITHUB_OUTPUT"), "a", encoding="utf-8") as stream:
		stream.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def prepare():
	mod_id, file_id = ids()
	category = file_category()
	description_override = os.environ.get("NEXUS_DESCRIPTION", "").strip()
	game_version = os.environ.get("NEXUS_GAME_VERSION", "").strip()
	if description_override and game_version:
		raise ValueError("Specify either a description override or a game version, not both")
	with open(required("GITHUB_EVENT_PATH"), encoding="utf-8") as stream:
		event = json.load(stream)
	release = event["release"]
	version = release["tag_name"]
	if event.get("action") != "published" or release["draft"] or release["prerelease"]:
		raise ValueError("Only published, non-prerelease GitHub releases are supported")
	if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
		raise ValueError("Release tag must be a numeric X.Y.Z version")
	name, mod_version = mod_info(Path("ModInfo.xml").read_bytes())
	if version != mod_version:
		raise ValueError("GitHub tag and ModInfo.xml version differ")
	changelog = changelog_from_readme(Path("README.md").read_text(encoding="utf-8"), version)
	files = nexus(f"/mods/{mod_id}/files")["data"]["mod_files"]
	if not any(str(item["id"]) == file_id for item in files):
		raise ValueError("Nexus file ID does not belong to the configured mod")
	versions = nexus(f"/mod-files/{file_id}/versions")["data"]["versions"]
	if any(item["version"] == version for item in versions):
		raise ValueError("This Nexus file version already exists; inspect it before recovery")
	if not versions:
		raise ValueError("The Nexus file has no existing versions")
	try:
		latest_position = max(Decimal(item["position"]) for item in versions)
		latest = [item for item in versions if Decimal(item["position"]) == latest_position]
	except InvalidOperation:
		raise ValueError("Nexus returned an invalid file version position") from None
	if len(latest) != 1 or latest[0]["category"] != category:
		raise ValueError(f"The latest Nexus file version is not a unique {category} file")
	mod = nexus(f"/mods/{mod_id}")["data"]
	description = description_override or updated_description(
		file_description(mod, file_id, latest[0]), game_version, latest[0]["version"])
	if not description or len(description) > 255:
		raise ValueError("Nexus file description must contain 1 to 255 characters")
	# The mod changelog and version belong to the main file
	if category == "main" and changelog_for(mod_id, version) is not None:
		raise ValueError("This Nexus changelog already exists; inspect it before recovery")
	pattern = re.compile(rf"{re.escape(name)}-{re.escape(version)}(?:-[^/\\]+)?\.zip")
	assets = [asset for asset in release["assets"] if pattern.fullmatch(asset["name"])
			  and asset["state"] == "uploaded"]
	if len(assets) != 1:
		raise ValueError(f"Expected one uploaded release zip for {name} {version}; found {len(assets)}")
	asset = assets[0]
	filename = asset["name"]
	if len(filename) > 50 or not re.fullmatch(r"[a-zA-Z0-9 _'().-]+", filename):
		raise ValueError("Release asset name is not valid as a Nexus file display name")
	directory = Path(required("RUNNER_TEMP")) / ("nexus-release-" + uuid.uuid4().hex)
	directory.mkdir()
	subprocess.run(["gh", "release", "download", version, "--repo", required("GITHUB_REPOSITORY"),
					"--pattern", filename, "--dir", str(directory)], check=True)
	archive = directory / filename
	if archive.stat().st_size != asset["size"]:
		raise ValueError("Downloaded release asset size differs from GitHub")
	digest = asset.get("digest")
	if digest:
		if not digest.startswith("sha256:"):
			raise ValueError("Unsupported GitHub release asset digest")
		with archive.open("rb") as stream:
			actual = hashlib.file_digest(stream, "sha256").hexdigest()
		if actual != digest.removeprefix("sha256:"):
			raise ValueError("Downloaded release asset digest differs from GitHub")
	with zipfile.ZipFile(archive) as zipped:
		bad_file = zipped.testzip()
		if bad_file:
			raise ValueError(f"Corrupt zip entry: {bad_file}")
		if mod_info(zipped.read(f"{name}/ModInfo.xml")) != (name, version):
			raise ValueError("Archive ModInfo.xml differs from release tag")
		archive_readme = zipped.read(f"{name}/README.md").decode("utf-8")
		if changelog_from_readme(archive_readme, version) != changelog:
			raise ValueError("Archive changelog differs from tagged README")
	output("archive", str(archive))
	output("version", version)
	output("display_name", filename)
	output("description", description)
	output("changelog", changelog if category == "main" else "")
	print(f"Validated GitHub release {version}, archive {filename}, and Nexus file {file_id}")


def verify():
	mod_id, file_id = ids()
	category = file_category()
	version = required("NEXUS_VERSION")
	version_id = required("NEXUS_VERSION_ID")
	description = required("NEXUS_DESCRIPTION")
	display_name = required("NEXUS_DISPLAY_NAME")
	expected = None
	if category == "main":
		expected = changelog_from_readme(Path("README.md").read_text(encoding="utf-8"), version)
	for attempt in range(6):
		mod = nexus(f"/mods/{mod_id}")["data"]
		versions = nexus(f"/mod-files/{file_id}/versions")["data"]["versions"]
		matches = [item for item in versions if str(item["id"]) == version_id]
		published = True
		if category == "main":
			entries = changelog_for(mod_id, version)
			published = (mod["version"] == version and entries is not None
						 and "\n".join(entries).strip() == expected)
		if (published and len(matches) == 1
				and matches[0]["version"] == version
				and matches[0]["name"] == display_name
				and matches[0]["category"] == category
				and file_description(mod, file_id, matches[0], allow_missing=True) == description):
			print(f"Verified Nexus mod {mod_id} and {category} file version {version_id} ({version})")
			return
		if attempt < 5:
			time.sleep(5)
	raise RuntimeError("Nexus verification failed; inspect the published file and changelog before retrying")


if __name__ == "__main__":
	try:
		if len(sys.argv) != 2 or sys.argv[1] not in ("prepare", "verify"):
			raise ValueError("Usage: release.py prepare|verify")
		{"prepare": prepare, "verify": verify}[sys.argv[1]]()
	except (ValueError, KeyError, OSError, RuntimeError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
		print(f"Release failed: {error}", file=sys.stderr)
		sys.exit(1)
