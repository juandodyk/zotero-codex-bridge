var ZoteroCodexBridge;

const ZCB_ENDPOINT = "/codex/v1";
const ZCB_TOKEN = "__CODEX_BRIDGE_TOKEN__";

function zcbLog(message) {
	Zotero.debug("Zotero Codex Bridge: " + message);
}

function install() {
	zcbLog("installed");
}

async function startup({ id, version, rootURI }) {
	zcbLog(`starting ${version}`);
	ZoteroCodexBridge = createBridge(version);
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

function createBridge(version) {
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
			result.children = item.getAttachments().concat(item.getNotes());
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

	async function applyPatch(item, patch) {
		requireObject(patch, "patch");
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

		await item.saveTx();
	}

	async function actionStatus() {
		return {
			bridgeVersion: version,
			zoteroVersion: Zotero.version,
			endpoint: ZCB_ENDPOINT,
			userLibraryID: Zotero.Libraries.userLibraryID,
			capabilities: [
				"status", "libraries.list", "selection.get", "item.get", "items.get",
				"items.search", "items.recent", "item.update", "items.update",
				"item.create", "items.trash", "items.restore", "collections.list",
				"collection.create", "collection.update", "duplicates.find"
			]
		};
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
				let collection = pane?.getSelectedCollection() || null;
				return {
					items: items.map(item => itemJSON(item, { children: !!input.children })),
					collection: collection ? collectionJSON(collection) : null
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
				let results = [];
				for (let update of updates) {
					let item = await getItem(update.item, { allowSelected: false });
					let before = itemJSON(item);
					await applyPatch(item, update.patch);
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

			case "items.trash": {
				let items = await getItems(input.items);
				if (!items.length) throw new Error("No items selected");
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
