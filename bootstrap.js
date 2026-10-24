var ZoteroCodexBridge;

const ZCB_ENDPOINT = "/codex/v1";
const ZCB_TOKEN = "__CODEX_BRIDGE_TOKEN__";
const ZCB_DATA_TYPES = ["collection", "item"];
const ZCB_LOAD_TIMEOUT_MS = 20000;
const ZCB_XPI_NAME = /^zotero-codex-bridge-[\w.-]+\.xpi$/;

function zcbLog(message) {
	Zotero.debug("Zotero Codex Bridge: " + message);
}

function install() {
	zcbLog("installed");
}

async function startup({ id, version, rootURI }) {
	zcbLog(`starting ${version}`);
	ZoteroCodexBridge = createBridge(version, id);
	Zotero.Server.Endpoints[ZCB_ENDPOINT] = ZoteroCodexBridge.Endpoint;
}

function shutdown() {
	if (Zotero.Server.Endpoints[ZCB_ENDPOINT] === ZoteroCodexBridge?.Endpoint) {
		delete Zotero.Server.Endpoints[ZCB_ENDPOINT];
	}
	ZoteroCodexBridge = undefined;
	zcbLog("stopped");
}

function uninstall() {
	zcbLog("uninstalled");
}

function createBridge(version, addonID) {
	function jsonResponse(status, body) {
		return [status, "application/json", JSON.stringify(body)];
	}

	function errorResponse(status, code, message, details) {
		return jsonResponse(status, {
			ok: false,
			error: { code, message, ...(details ? { details } : {}) }
		});
	}

	function requireObject(value, name) {
		if (!value || typeof value !== "object" || Array.isArray(value)) {
			throw new Error(`${name} must be an object`);
		}
		return value;
	}

	function getLibraryID(value) {
		if (value === undefined || value === null || value === "") {
			return Zotero.Libraries.userLibraryID;
		}
		let libraryID = Number(value);
		if (!Number.isInteger(libraryID) || !Zotero.Libraries.get(libraryID)) {
			throw new Error(`Unknown libraryID '${value}'`);
		}
		return libraryID;
	}

	async function getItem(ref, { allowSelected = true } = {}) {
		ref = ref || {};
		if (ref.id !== undefined) {
			let item = await Zotero.Items.getAsync(Number(ref.id));
			if (!item) throw new Error(`Item id '${ref.id}' not found`);
			return item;
		}
		if (ref.key) {
			let item = await Zotero.Items.getByLibraryAndKeyAsync(getLibraryID(ref.libraryID), ref.key);
			if (!item) throw new Error(`Item key '${ref.key}' not found`);
			return item;
		}
		if (allowSelected) {
			let selected = Zotero.getActiveZoteroPane()?.getSelectedItems() || [];
			if (selected.length !== 1) {
				throw new Error(`Expected exactly one selected item; found ${selected.length}`);
			}
			return selected[0];
		}
		throw new Error("Item reference requires key or id");
	}

	async function getItems(refs, { defaultSelected = true } = {}) {
		if (!refs || !refs.length) {
			if (!defaultSelected) return [];
			return Zotero.getActiveZoteroPane()?.getSelectedItems() || [];
		}
		let items = [];
		for (let ref of refs) items.push(await getItem(ref, { allowSelected: false }));
		return items;
	}

	function itemJSON(item, options = {}) {
		let data = item.toJSON();
		let result = {
			id: item.id,
			key: item.key,
			libraryID: item.libraryID,
			libraryName: item.library?.name || "",
			version: item.version,
			itemType: item.itemType,
			deleted: !!item.deleted,
			parentKey: item.parentKey || null,
			data
		};
		if (options.children) {
			result.children = item.getAttachments().concat(item.getNotes())
				.map(id => Zotero.Items.get(id))
				.filter(Boolean)
				.map(child => itemJSON(child));
		}
		return result;
	}

	function collectionJSON(collection) {
		return {
			id: collection.id,
			key: collection.key,
			libraryID: collection.libraryID,
			name: collection.name,
			parentKey: collection.parentKey || null,
			version: collection.version,
			deleted: !!collection.deleted
		};
	}

	function getCollection(ref, libraryID) {
		if (!ref) throw new Error("Collection reference required");
		if (typeof ref === "string") ref = { key: ref };
		if (ref.id !== undefined) {
			let collection = Zotero.Collections.get(Number(ref.id));
			if (!collection) throw new Error(`Collection id '${ref.id}' not found`);
			return collection;
		}
		let collection = Zotero.Collections.getByLibraryAndKey(
			getLibraryID(ref.libraryID ?? libraryID), ref.key
		);
		if (!collection) throw new Error(`Collection key '${ref.key}' not found`);
		return collection;
	}

	// Checks everything that can be checked without mutating the item, so a
	// batch can fail before any item is saved.
	function validatePatch(item, patch) {
		requireObject(patch, "patch");
		if (patch.itemType !== undefined && !Zotero.ItemTypes.getID(patch.itemType)) {
			throw new Error(`Unknown itemType '${patch.itemType}'`);
		}
		if (patch.fields !== undefined) {
			requireObject(patch.fields, "patch.fields");
			for (let field of Object.keys(patch.fields)) {
				if (!Zotero.ItemFields.getID(field)) throw new Error(`Unknown item field '${field}'`);
			}
		}
		for (let name of ["tagsAdd", "tagsRemove", "collectionsAdd", "collectionsRemove"]) {
			if (patch[name] !== undefined && !Array.isArray(patch[name])) {
				throw new Error(`patch.${name} must be an array`);
			}
		}
		for (let ref of (patch.collectionsAdd || []).concat(patch.collectionsRemove || [])) {
			getCollection(ref, item.libraryID);
		}
	}

	async function applyPatch(item, patch) {
		validatePatch(item, patch);
		try {
			setPatch(item, patch);
			await item.saveTx();
		}
		catch (error) {
			// Drop unsaved in-memory changes so the cached item matches the database.
			if (item.id) {
				try {
					await item.reload(null, true);
				}
				catch (reloadError) {
					Zotero.logError(reloadError);
				}
			}
			throw error;
		}
	}

	function setPatch(item, patch) {
		if (patch.itemType !== undefined) {
			let typeID = Zotero.ItemTypes.getID(patch.itemType);
			if (!typeID) throw new Error(`Unknown itemType '${patch.itemType}'`);
			item.setType(typeID);
		}

		if (patch.fields !== undefined) {
			requireObject(patch.fields, "patch.fields");
			for (let [field, value] of Object.entries(patch.fields)) {
				if (!Zotero.ItemFields.getID(field)) throw new Error(`Unknown item field '${field}'`);
				item.setField(field, value === null ? false : value);
			}
		}

		if (patch.creators !== undefined) item.setCreators(patch.creators);
		if (patch.tags !== undefined) item.setTags(patch.tags);
		if (patch.collections !== undefined) item.setCollections(patch.collections);
		if (patch.relations !== undefined) item.setRelations(patch.relations);
		if (patch.parentKey !== undefined) item.parentKey = patch.parentKey || false;
		if (patch.inPublications !== undefined) item.inPublications = !!patch.inPublications;
		if (patch.deleted !== undefined) item.deleted = !!patch.deleted;

		if (patch.tagsAdd || patch.tagsRemove) {
			let tags = item.getTags().map(tag => ({ tag: tag.tag, type: tag.type || 0 }));
			let remove = new Set((patch.tagsRemove || []).map(tag => typeof tag === "string" ? tag : tag.tag));
			tags = tags.filter(tag => !remove.has(tag.tag));
			let existing = new Set(tags.map(tag => tag.tag));
			for (let tag of patch.tagsAdd || []) {
				tag = typeof tag === "string" ? { tag, type: 0 } : tag;
				if (!existing.has(tag.tag)) tags.push(tag);
			}
			item.setTags(tags);
		}

		if (patch.collectionsAdd || patch.collectionsRemove) {
			let collections = new Set(item.getCollections());
			for (let ref of patch.collectionsAdd || []) collections.add(getCollection(ref, item.libraryID).id);
			for (let ref of patch.collectionsRemove || []) collections.delete(getCollection(ref, item.libraryID).id);
			item.setCollections([...collections]);
		}
	}

	function dataLoaded() {
		return Zotero.Libraries.getAll().every(
			library => ZCB_DATA_TYPES.every(type => library.getDataLoaded(type))
		);
	}

	// Right after startup Zotero is still loading item data, and reading an item
	// then fails with errors like "'relations' not loaded". Zotero's own local API
	// waits the same way before serving requests.
	async function waitForData() {
		let load = (async () => {
			for (let library of Zotero.Libraries.getAll()) {
				for (let type of ZCB_DATA_TYPES) {
					if (!library.getDataLoaded(type)) await library.waitForDataLoad(type);
				}
			}
		})();
		let timeout = Zotero.Promise.delay(ZCB_LOAD_TIMEOUT_MS).then(() => false);
		return Promise.race([load.then(() => true), timeout]);
	}

	async function actionStatus() {
		return {
			bridgeVersion: version,
			ready: dataLoaded(),
			zoteroVersion: Zotero.version,
			endpoint: ZCB_ENDPOINT,
			userLibraryID: Zotero.Libraries.userLibraryID,
			capabilities: [
				"status", "libraries.list", "selection.get", "item.get", "items.get",
				"items.search", "items.recent", "item.update", "items.update",
				"item.create", "item.importPrepared", "item.attach", "items.trash", "items.restore", "collections.list",
				"collection.create", "collection.update", "duplicates.find", "items.select",
				"attachments.rename", "bridge.update"
			]
		};
	}

	function attachmentSpec(value) {
		let spec = requireObject(value, "attachment");
		let sources = ["path", "url"].filter(field => spec[field]);
		if (sources.length !== 1) {
			throw new Error("Each attachment requires exactly one of 'path' or 'url'");
		}
		if (spec.contentType && !Zotero.Attachments.FIND_AVAILABLE_FILE_TYPES.includes(spec.contentType)) {
			throw new Error(`Unsupported attachment content type '${spec.contentType}'`);
		}
		if (spec.url && !/^https?:\/\/[^\s]+$/.test(spec.url)) {
			throw new Error(`Invalid attachment URL '${spec.url}'`);
		}
		return spec;
	}

	function attachmentSpecs(value, library) {
		let attachments = value || [];
		if (!Array.isArray(attachments)) throw new Error("attachments must be an array");
		if (attachments.length > 10) throw new Error("At most 10 attachments are allowed per request");
		attachments = attachments.map(attachmentSpec);
		if (attachments.length && !library.filesEditable) {
			throw new Error(`Files cannot be added to library '${library.name}'`);
		}
		return attachments;
	}

	async function importAttachment(parent, spec) {
		let options = {
			libraryID: parent.libraryID,
			parentItemID: parent.id,
			title: spec.title,
			contentType: spec.contentType,
			fileBaseName: spec.fileBaseName
		};
		if (spec.path) {
			let file;
			try {
				file = Zotero.File.pathToFile(spec.path);
			}
			catch (error) {
				throw new Error(`Attachment path must be absolute: ${spec.path}`);
			}
			if (!file.exists()) {
				throw new Error(`Attachment file not found: ${spec.path}`);
			}
			let detectedType = await Zotero.MIME.getMIMETypeFromFile(file);
			if (!Zotero.Attachments.FIND_AVAILABLE_FILE_TYPES.includes(detectedType)) {
				throw new Error(`Attachment file is '${detectedType}', not a supported PDF or EPUB`);
			}
			if (spec.contentType && spec.contentType !== detectedType) {
				throw new Error(
					`Attachment content type mismatch: expected '${spec.contentType}', detected '${detectedType}'`
				);
			}
			options.contentType = detectedType;
			return Zotero.Attachments.importFromFile({ ...options, file: spec.path });
		}
		return Zotero.Attachments.importFromURL({
			...options,
			url: spec.url,
			referrer: spec.referrer,
			renameIfAllowedType: spec.renameIfAllowedType !== false
		});
	}

	// Selects items in the main window, switching collection or library if they
	// are not visible in the current view, as "Show in Library" does.
	async function selectItems(input) {
		let pane = Zotero.getActiveZoteroPane();
		if (!pane) throw new Error("No Zotero window is open");
		if (!input.items?.length && !input.item) throw new Error("items.select requires item or items");
		let items = input.items?.length ? await getItems(input.items) : [await getItem(input.item, { allowSelected: false })];
		if (items.length > 100) throw new Error("At most 100 items can be selected per request");
		if (new Set(items.map(item => item.libraryID)).size > 1) {
			throw new Error("Items from different libraries cannot be selected together");
		}
		await pane.selectItems(items.map(item => item.id), { inLibraryRoot: !!input.inLibraryRoot });
		Zotero.getMainWindow()?.focus();
		let selected = new Set(pane.getSelectedItems().map(item => item.id));
		return {
			selected: items.filter(item => selected.has(item.id)).map(item => item.key),
			notSelected: items.filter(item => !selected.has(item.id)).map(item => item.key),
			collections: (pane.getSelectedCollections?.() || []).map(collectionJSON)
		};
	}

	// Attachments to rename for a reference: the attachment itself, or every
	// stored file attachment of a regular item.
	function renameTargets(item) {
		if (item.isRegularItem()) {
			return item.getAttachments()
				.map(id => Zotero.Items.get(id))
				.filter(child => child && !child.deleted && child.isStoredFileAttachment() && !child.isSnapshotAttachment());
		}
		if (!item.isAttachment() || item.isTopLevelItem()) {
			throw new Error(`Item ${item.key} is neither a regular item nor a child attachment`);
		}
		return [item];
	}

	// Mirrors Zotero's "Rename File from Parent Metadata", using the library's
	// file-renaming template, and never overwrites an existing file.
	async function renameAttachment(attachment, dryRun) {
		let entry = { key: attachment.key, parentKey: attachment.parentKey, oldName: attachment.attachmentFilename };
		if (!attachment.isStoredFileAttachment()) {
			return { ...entry, status: "skipped", reason: "only files in Zotero storage are renamed, not linked files or URLs" };
		}
		if (attachment.isSnapshotAttachment()) {
			return { ...entry, status: "skipped", reason: "web snapshots are not renamed" };
		}
		let parent = attachment.parentItem;
		let path = await attachment.getFilePathAsync();
		let baseName = Zotero.Attachments.getFileBaseNameFromItem(parent, { attachmentTitle: attachment.getField("title") });
		let ext = path
			? (Zotero.Attachments.getCorrectFileExtension?.(attachment) ?? Zotero.File.getExtension(path))
			: (entry.oldName.match(/\.([^.]+)$/)?.[1] || "");
		entry.newName = baseName + (ext ? "." + ext : "");
		entry.filePresent = !!path;
		if (entry.newName === entry.oldName) return { ...entry, status: "unchanged" };
		if (dryRun) return { ...entry, status: "planned" };

		let oldBaseName = entry.oldName.replace(/\.[^.]+$/, "");
		if (path) {
			// Positional booleans (overwrite=false, unique=true) work across Zotero versions.
			let renamed = await attachment.renameAttachmentFile(entry.newName, false, true);
			if (renamed !== true) {
				return { ...entry, status: "failed", reason: renamed === -1 ? "destination file exists" : "rename failed" };
			}
		}
		else {
			// Not downloaded locally: update the stored name, as Zotero does.
			attachment.attachmentFilename = entry.newName;
		}
		let title = attachment.getField("title").toLowerCase();
		if (title === oldBaseName.toLowerCase() || title === entry.oldName.toLowerCase()) {
			attachment.setAutoAttachmentTitle();
		}
		if (attachment.hasChanged()) await attachment.saveTx();
		return { ...entry, newName: attachment.attachmentFilename, status: "renamed" };
	}

	async function renameAttachments(input) {
		let refs = await getItems(input.items);
		if (!refs.length) throw new Error("No items given or selected");
		if (refs.length > 100) throw new Error("At most 100 items can be renamed per request");
		let attachments = new Map();
		for (let item of refs) {
			if (!Zotero.Libraries.get(item.libraryID).filesEditable) {
				throw new Error(`Files cannot be changed in library '${item.library.name}'`);
			}
			for (let attachment of renameTargets(item)) attachments.set(attachment.id, attachment);
		}
		let results = [];
		for (let attachment of attachments.values()) {
			try {
				results.push(await renameAttachment(attachment, !!input.dryRun));
			}
			catch (error) {
				results.push({ key: attachment.key, parentKey: attachment.parentKey, status: "failed", reason: error.message || String(error) });
			}
		}
		return results;
	}

	// Upgrades this plugin in place from a locally built XPI, the same way the
	// Plugins window installs from a file; Zotero 7+ swaps it without a restart.
	// Only this plugin's own ID is accepted, and never an older version.
	async function updateBridge(input) {
		let path = String(input.path || "");
		let name = path.split("/").pop();
		if (!path.startsWith("/") || !ZCB_XPI_NAME.test(name)) {
			throw new Error("path must be an absolute path to a zotero-codex-bridge-<version>.xpi file");
		}
		let file = Zotero.File.pathToFile(path);
		if (!file.exists()) throw new Error(`XPI not found: ${path}`);

		let { AddonManager } = ChromeUtils.importESModule("resource://gre/modules/AddonManager.sys.mjs");
		let install = await AddonManager.getInstallForFile(file);
		if (!install || install.state !== AddonManager.STATE_DOWNLOADED || !install.addon) {
			install?.cancel();
			throw new Error(`Not a valid plugin XPI: ${path}`);
		}
		let { id, version: newVersion } = install.addon;
		let comparison = Services.vc.compare(newVersion, version);
		let problem = id !== addonID
			? `XPI is for '${id}', not this plugin ('${addonID}')`
			: comparison < 0 ? `Refusing to downgrade from ${version} to ${newVersion}`
			: comparison === 0 && !input.allowSameVersion ? `Version ${version} is already installed; pass allowSameVersion to reinstall`
			: null;
		if (problem) {
			install.cancel();
			throw new Error(problem);
		}
		// Installing shuts this copy of the bridge down, so answer first.
		Zotero.Promise.delay(250)
			.then(() => install.install())
			.catch(error => Zotero.logError(error));
		return { scheduled: true, id, fromVersion: version, toVersion: newVersion };
	}

	async function dispatch(action, input) {
		switch (action) {
			case "status":
				return actionStatus();

			case "libraries.list":
				return Zotero.Libraries.getAll().map(library => ({
					libraryID: library.libraryID,
					name: library.name,
					type: library.libraryType,
					editable: !!library.editable,
					filesEditable: !!library.filesEditable
				}));

			case "selection.get": {
				let pane = Zotero.getActiveZoteroPane();
				let items = pane?.getSelectedItems() || [];
				let collections = pane?.getSelectedCollections
					? pane.getSelectedCollections()
					: [pane?.getSelectedCollection()].filter(Boolean);
				let collection = collections.length === 1 ? collections[0] : null;
				return {
					items: items.map(item => itemJSON(item, { children: !!input.children })),
					collection: collection ? collectionJSON(collection) : null,
					collections: collections.map(collectionJSON)
				};
			}

			case "item.get":
				return itemJSON(await getItem(input.item), { children: !!input.children });

			case "items.get":
				return (await getItems(input.items)).map(item => itemJSON(item, { children: !!input.children }));

			case "items.search": {
				let libraryID = getLibraryID(input.libraryID);
				let search = new Zotero.Search();
				search.libraryID = libraryID;
				if (input.query) search.addCondition(`quicksearch-${input.mode || "titleCreatorYear"}`, "contains", input.query);
				else search.addCondition("noChildren", "true");
				if (input.collection) search.addCondition("collectionID", "is", getCollection(input.collection, libraryID).id);
				if (input.tag) search.addCondition("tag", "is", input.tag);
				if (input.collection && input.recursive) search.addCondition("recursive", "true");
				if (input.itemType) search.addCondition("itemType", "is", input.itemType);
				if (input.includeDeleted) search.addCondition("includeDeleted", "true");
				let ids = [...new Set(await search.search())];
				let items = await Zotero.Items.getAsync(ids);
				items.sort((a, b) => (b.dateModified || "").localeCompare(a.dateModified || ""));
				let limit = Math.max(1, Math.min(Number(input.limit) || 50, 500));
				return items.slice(0, limit).map(item => itemJSON(item));
			}

			case "items.recent": {
				let libraryID = getLibraryID(input.libraryID);
				let limit = Math.max(1, Math.min(Number(input.limit) || 25, 500));
				let ids = await Zotero.DB.columnQueryAsync(
					"SELECT itemID FROM items WHERE libraryID=? ORDER BY dateModified DESC LIMIT ?",
					[libraryID, limit]
				);
				return (await Zotero.Items.getAsync(ids)).map(item => itemJSON(item));
			}

			case "item.update": {
				let item = await getItem(input.item);
				let before = itemJSON(item);
				await applyPatch(item, input.patch);
				return { before, after: itemJSON(item) };
			}

			case "items.update": {
				let updates = input.updates || [];
				if (!Array.isArray(updates) || !updates.length) throw new Error("updates must be a non-empty array");
				if (updates.length > 100) throw new Error("At most 100 updates are allowed per request");
				let items = [];
				for (let [index, update] of updates.entries()) {
					try {
						let item = await getItem(update?.item, { allowSelected: false });
						validatePatch(item, update.patch);
						items.push(item);
					}
					catch (error) {
						throw new Error(`Update ${index} is invalid; no items were changed: ${error.message || error}`);
					}
				}
				let results = [];
				for (let [index, item] of items.entries()) {
					let before = itemJSON(item);
					try {
						await applyPatch(item, updates[index].patch);
					}
					catch (error) {
						let applied = results.map(result => result.after.key);
						throw new Error(
							`Update ${index} (item ${item.key}) failed after ${applied.length} item(s) were saved`
							+ `${applied.length ? ` [${applied.join(", ")}]` : ""}: ${error.message || error}`
						);
					}
					results.push({ before, after: itemJSON(item) });
				}
				return results;
			}

			case "item.create": {
				let data = requireObject(input.data, "data");
				let item = new Zotero.Item(data.itemType || "document");
				item.libraryID = getLibraryID(input.libraryID);
				item.fromJSON(data, { strict: true });
				await item.saveTx();
				return itemJSON(item);
			}

			case "item.importPrepared": {
				let data = requireObject(input.data, "data");
				let libraryID = getLibraryID(input.libraryID);
				let library = Zotero.Libraries.get(libraryID);
				if (!library.editable) throw new Error(`Library '${library.name}' is not editable`);
				let attachments = attachmentSpecs(input.attachments, library);

				let itemType = data.itemType || "document";
				if (["attachment", "note", "annotation"].includes(itemType)) {
					throw new Error(`Prepared imports cannot create top-level '${itemType}' items`);
				}
				let item = new Zotero.Item(itemType);
				item.libraryID = libraryID;
				let itemData = { ...data };
				delete itemData.collections;
				item.fromJSON(itemData, { strict: true });
				if (input.collections) {
					if (!Array.isArray(input.collections)) throw new Error("collections must be an array");
					item.setCollections(input.collections.map(ref => getCollection(ref, libraryID).id));
				}
				await item.saveTx();

				let imported = [];
				try {
					for (let spec of attachments) {
						imported.push(await importAttachment(item, spec));
					}
				}
				catch (error) {
					await Zotero.Items.trashTx([item.id]);
					throw new Error(
						`Attachment import failed; the new parent item was moved to Trash: ${error.message || error}`
					);
				}
				return {
					item: itemJSON(item),
					attachments: imported.map(attachment => itemJSON(attachment))
				};
			}

			case "item.attach": {
				let item = await getItem(input.item);
				if (!item.isRegularItem()) {
					throw new Error(`Item ${item.key} is a '${item.itemType}' item; attachments need a regular parent item`);
				}
				if (item.deleted) throw new Error(`Item ${item.key} is in the Trash`);
				let library = Zotero.Libraries.get(item.libraryID);
				if (!library.editable) throw new Error(`Library '${library.name}' is not editable`);
				let attachments = attachmentSpecs(input.attachments, library);
				if (!attachments.length) throw new Error("attachments must be a non-empty array");

				let imported = [];
				try {
					for (let spec of attachments) {
						imported.push(await importAttachment(item, spec));
					}
				}
				catch (error) {
					// Leave the parent as it was; earlier files from this request go to the Trash.
					if (imported.length) await Zotero.Items.trashTx(imported.map(attachment => attachment.id));
					throw new Error(
						`Attachment ${imported.length} failed`
						+ `${imported.length ? `; ${imported.length} attachment(s) added by this request were moved to Trash` : ""}`
						+ `: ${error.message || error}`
					);
				}
				return {
					item: itemJSON(item),
					attachments: imported.map(attachment => itemJSON(attachment))
				};
			}

			case "items.trash": {
				// Without explicit refs, trash only a single selected item, never a whole selection.
				let items = input.items?.length ? await getItems(input.items) : [await getItem(null)];
				await Zotero.Items.trashTx(items.map(item => item.id));
				return items.map(item => ({ id: item.id, key: item.key, deleted: true }));
			}

			case "items.restore": {
				let items = await getItems(input.items);
				for (let item of items) {
					item.deleted = false;
					await item.saveTx();
				}
				return items.map(item => itemJSON(item));
			}

			case "collections.list": {
				let libraryID = getLibraryID(input.libraryID);
				let collections = Zotero.Collections.getByLibrary(libraryID, true) || [];
				return collections.map(collectionJSON).sort((a, b) => a.name.localeCompare(b.name));
			}

			case "collection.create": {
				let collection = new Zotero.Collection();
				collection.libraryID = getLibraryID(input.libraryID);
				collection.name = String(input.name || "").trim();
				if (!collection.name) throw new Error("Collection name is required");
				if (input.parent) collection.parentID = getCollection(input.parent, collection.libraryID).id;
				await collection.saveTx();
				return collectionJSON(collection);
			}

			case "collection.update": {
				let collection = getCollection(input.collection, input.libraryID);
				let before = collectionJSON(collection);
				if (input.name !== undefined) collection.name = String(input.name).trim();
				if (input.parent !== undefined) collection.parentID = input.parent ? getCollection(input.parent, collection.libraryID).id : false;
				if (input.deleted !== undefined) collection.deleted = !!input.deleted;
				await collection.saveTx();
				return { before, after: collectionJSON(collection) };
			}

			case "items.select":
				return selectItems(input);

			case "attachments.rename":
				return renameAttachments(input);

			case "bridge.update":
				return updateBridge(input);

			case "duplicates.find": {
				let libraryID = getLibraryID(input.libraryID);
				let duplicates = new Zotero.Duplicates(libraryID);
				await duplicates._findDuplicates();
				let allIDs = duplicates._sets.findAll(true);
				let seen = new Set();
				let groups = [];
				for (let id of allIDs) {
					if (seen.has(id)) continue;
					let ids = duplicates.getSetItemsByItemID(id);
					ids.forEach(value => seen.add(value));
					if (ids.length > 1) groups.push((await Zotero.Items.getAsync(ids)).map(item => itemJSON(item)));
				}
				let limit = Math.max(1, Math.min(Number(input.limit) || 50, 200));
				return groups.slice(0, limit);
			}

			default:
				throw new Error(`Unknown action '${action}'`);
		}
	}

	class Endpoint {
		supportedMethods = ["GET", "POST"];
		supportedDataTypes = ["application/json"];

		async init(request) {
			let token = request.headers["x-codex-zotero-token"];
			if (!token || token !== ZCB_TOKEN) {
				return errorResponse(401, "unauthorized", "Missing or invalid bridge token");
			}

			let payload = request.method === "GET"
				? { action: request.searchParams.get("action") || "status", input: {} }
				: (request.data || {});
			if (!payload.action) return errorResponse(400, "missing_action", "Request action is required");
			try {
				if (payload.action !== "status" && !await waitForData()) {
					return errorResponse(
						503, "not_ready",
						"Zotero is still loading library data; nothing was changed. Retry shortly."
					);
				}
				let result = await dispatch(payload.action, payload.input || {});
				return jsonResponse(200, { ok: true, action: payload.action, result });
			}
			catch (error) {
				Zotero.logError(error);
				return errorResponse(400, "action_failed", error.message || String(error));
			}
		}
	}

	return { Endpoint };
}
