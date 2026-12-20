VENV := $(CURDIR)/.venv
export PATH := $(VENV)/bin:$(PATH)

.PHONY: setup plugin theme dev test dev-vault obsidian

setup:          ## venv with node, SingleFile, the sidecar (editable, with GLiNER and Whisper) and plugin packages
	test -d $(VENV) || uv venv -q --python 3.12 $(VENV)
	test -x $(VENV)/bin/node || { uv pip install -q --python $(VENV) nodeenv && $(VENV)/bin/nodeenv -p --node=lts -q; }
	uv pip install -q --python $(VENV) -e 'sidecar[dev,entities,video,bedrock]'
	# The shared Python package: a local checkout of sharable_assets wins, so its changes show at once.
	test ! -d ../sharable_assets/python || uv pip install -q --python $(VENV) -e ../sharable_assets/python
	npm install -g --silent single-file-cli@2.18.5
	cd plugin && npm ci

plugin:         ## type-check and build plugin/main.js
	cd plugin && npm run build

theme:          ## rebuild theme/theme.css: embed fonts, check tokens and contrast
	cd theme && npm ci --silent && npm run build

dev:            ## rebuild the plugin on every change
	cd plugin && npm run dev

test:           ## plugin (vitest) and sidecar (pytest) tests
	cd plugin && npm test
	python -m pytest sidecar -q

dev-vault: plugin  ## a scratch vault in dev-vault/ with the plugin symlinked
	scripts/new-vault.sh dev-vault --link

obsidian:       ## open dev-vault/ in its own Obsidian profile (DevTools on port 9333)
	scripts/dev-obsidian.sh
