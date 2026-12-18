build: let a machine choose which packages it stows

make install stowed all seven and failed if any conflicted, so it could never
succeed on a machine that only wants some. PACKAGES now reads packages.local
when present, and make status lists every package, marking the ones this
machine skips.

Chosen over detecting the OS because the OS is a proxy: what makes a package
inapplicable here is a real config already at its target, which says nothing
about the platform.
