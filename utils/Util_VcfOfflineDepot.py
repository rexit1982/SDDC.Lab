#!/usr/bin/env python3

##
##      Project: SDDC.Lab
##      Authors: Luis Chanu & Rutger Blom
##     Filename: utils/Util_VcfOfflineDepot.py
##
## This script checks if an offline depot contains all the files needed to deploy a VCF release.  It can also copy files
## which were downloaded by hand from the Broadcom Support Portal to the correct directories of the depot.
##
## Instructions
## ============
##   1) Place the offline depot metadata of the VCF release in the depot, so that this file exists:
##         <Depot>/PROD/metadata/productVersionCatalog/v1/productVersionCatalog.json
##   2) Download the binaries of the VCF release to any directory.  Do not rename or extract them.
##   3) Run this script on the depot server to see which files are missing, and what would be copied.
##   4) Run it again with "--copy" to copy the files.  Existing files with the correct size are not replaced.
##
##   The web root of the depot must be the directory which contains PROD.
##   Only Python 3.6 or later is required.  The script ends with exit code 0 if the depot is complete, and 1 if it is not.
##
## Examples
## ========
##   Check a depot over the network:
##      ./Util_VcfOfflineDepot.py --release 9.1.2.0 --url http://192.168.1.10:80
##
##   Check a depot on this server, and show which downloaded files would be copied to it:
##      ./Util_VcfOfflineDepot.py --release 9.1.2.0 --depot /var/www/html --downloads /data/downloads
##
##   Copy the downloaded files to the depot:
##      ./Util_VcfOfflineDepot.py --release 9.1.2.0 --depot /var/www/html --downloads /data/downloads --copy
##

import argparse
import base64
import json
import os
import shutil
import ssl
import sys
import urllib.error
import urllib.request

CATALOG = "PROD/metadata/productVersionCatalog/v1/productVersionCatalog.json"
MANIFEST = "PROD/metadata/manifest/v1/vcfManifest.json"
METADATA = [
    CATALOG,
    "PROD/metadata/productVersionCatalog/v1/productVersionCatalog.sig",
    MANIFEST,
    "PROD/metadata/Compatibility/v1/VmwareCompatibilityData.json",
    "PROD/vsan/hcl/all.json",
    "PROD/vsan/hcl/lastupdatedtime.json",
]


class LocalDepot:
    """A depot in a directory of this server."""

    def __init__(self, root):
        self.root = root

    def read(self, path):
        with open(os.path.join(self.root, path), "rb") as handle:
            return handle.read()

    def size(self, path):
        """Size of a file, or None if it does not exist."""
        full = os.path.join(self.root, path)
        return os.path.getsize(full) if os.path.isfile(full) else None


class WebDepot:
    """A depot which is reached over HTTP or HTTPS."""

    def __init__(self, url, username, password):
        self.url = url.rstrip("/")
        self.headers = {}
        if username:
            login = "{}:{}".format(username, password or "").encode()
            self.headers["Authorization"] = "Basic " + base64.b64encode(login).decode()
        self.context = ssl.create_default_context()
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE

    def open(self, path, method):
        request = urllib.request.Request(self.url + "/" + path, headers=self.headers, method=method)
        return urllib.request.urlopen(request, timeout=60, context=self.context)

    def read(self, path):
        with self.open(path, "GET") as response:
            return response.read()

    def size(self, path):
        """Size of a file, -1 if the server does not tell the size, or None if it does not exist."""
        try:
            with self.open(path, "HEAD") as response:
                return int(response.headers.get("Content-Length") or -1)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise


def release_content(depot, release):
    """Component versions of the release, and names of its components which are not needed for a deployment, according to
    the release manifest (both are empty if the release is not listed)."""
    try:
        manifest = json.loads(depot.read(MANIFEST).decode("utf-8-sig"))
    except (OSError, ValueError):
        return set(), set()
    for entry in manifest.get("releases") or []:
        if entry.get("version") == release:
            bom = entry.get("bom") or []
            return ({item["version"] for item in bom if item.get("version")},
                    {item.get("name") for item in bom if item.get("automatedInstall") is False})
    return set(), set()


def required_files(catalog, release, versions, optional):
    """List of (component, path, size) of the installation files which belong to the release."""
    files = {}
    for component, items in sorted((catalog.get("patches") or {}).items()):
        if component in optional:
            continue
        for item in items:
            version = item.get("productVersion") or ""
            if version not in versions and not version.startswith(release + "."):
                continue
            for bundle in (item.get("artifacts") or {}).get("bundles") or []:
                if bundle.get("type") != "INSTALL":
                    continue
                for binary in bundle.get("binaries") or []:
                    if binary.get("fileName"):
                        path = "PROD/COMP/{}/{}".format(component, binary["fileName"])
                        files[path] = (component, path, binary.get("size"))
    return [files[path] for path in sorted(files)]


def find_downloads(directory):
    """Downloaded files by name."""
    found = {}
    for root, _, names in os.walk(directory):
        for name in names:
            found.setdefault(name, []).append(os.path.join(root, name))
    return found


def matches(actual, expected):
    return actual is not None and (expected is None or actual == -1 or actual == int(expected))


def main():
    parser = argparse.ArgumentParser(description="Check or fill an offline depot for VCF.")
    parser.add_argument("--release", required=True, help="VCF release, for example 9.1.2.0")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--depot", help="directory on this server which contains PROD")
    where.add_argument("--url", help="address of the depot, for example http://192.168.1.10:80")
    parser.add_argument("--username", help="user name of the depot (with --url)")
    parser.add_argument("--password", help="password of the depot (with --url)")
    parser.add_argument("--downloads", help="directory which contains the downloaded files (with --depot)")
    parser.add_argument("--copy", action="store_true", help="copy the downloaded files to the depot")
    parser.add_argument("--all", action="store_true", help="include components which are not needed for a deployment")
    args = parser.parse_args()
    if args.downloads and not args.depot:
        parser.error("--downloads requires --depot")
    if args.copy and not args.downloads:
        parser.error("--copy requires --downloads")
    if args.downloads and not os.path.isdir(args.downloads):
        parser.error("directory not found: " + args.downloads)

    depot = LocalDepot(args.depot) if args.depot else WebDepot(args.url, args.username, args.password)
    try:
        catalog = json.loads(depot.read(CATALOG).decode("utf-8-sig"))
    except (OSError, ValueError) as error:
        sys.exit("Can not read {} from the depot: {}\nAdd the offline depot metadata first, and verify that the depot "
                 "is the directory which contains PROD.".format(CATALOG, error))

    versions, optional = release_content(depot, args.release)
    files = required_files(catalog, args.release, versions, set() if args.all else optional)
    if not files:
        sys.exit("The catalog of the depot has no installation files for VCF {}.  The metadata may be too old.".format(args.release))

    downloads = find_downloads(args.downloads) if args.downloads else {}
    problems = 0
    for path in METADATA:
        if depot.size(path) is None:
            print("MISSING      {}".format(path))
            problems += 1
    for _, path, expected in files:
        actual = depot.size(path)
        if matches(actual, expected):
            print("OK           {}".format(path))
            continue
        source = next((name for name in downloads.get(os.path.basename(path), []) if matches(os.path.getsize(name), expected)), None)
        if source and args.copy:
            target = os.path.join(args.depot, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(source, target + ".part")
            os.replace(target + ".part", target)
            print("COPIED       {}".format(path))
            continue
        problems += 1
        if source:
            print("WOULD COPY   {}  (from {})".format(path, source))
        elif actual is None:
            print("MISSING      {}".format(path))
        else:
            print("WRONG SIZE   {}  ({} bytes instead of {})".format(path, actual, expected))
        if not source and os.path.basename(path) in downloads:
            print("             The downloaded file has the wrong size: {}".format(downloads[os.path.basename(path)][0]))

    components = sorted({component for component, _, _ in files})
    print("\nVCF {} needs {} files of these components: {}".format(args.release, len(files), ", ".join(components)))
    print("The depot is complete." if not problems else "{} files are not in place.".format(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
