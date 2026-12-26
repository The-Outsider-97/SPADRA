export class ModellerApi {
    api;
    constructor(api) {
        this.api = api;
    }
    info() { return this.api.get("/modeller"); }
    catalog() { return this.api.get("/modeller/catalog"); }
    create(body) { return this.api.post("/modeller/new", body); }
    open(body) { return this.api.post("/modeller/open", body); }
    openUpload(file) { return this.api.upload(`/modeller/import?name=${encodeURIComponent(file.name)}`, file); }
    state(sid) { return this.api.get(`/modeller/${sid}`); }
    op(sid, op, args = {}, opts = {}) {
        return this.api.post(`/modeller/${sid}/op`, { op, args, ...(opts.view === undefined ? {} : { view: opts.view }), ...(opts.expected_revision === undefined ? {} : { expected_revision: opts.expected_revision }) });
    }
    preview(sid, op, args = {}) { return this.api.post(`/modeller/${sid}/preview`, { op, args }); }
    undo(sid) { return this.api.post(`/modeller/${sid}/undo`); }
    redo(sid) { return this.api.post(`/modeller/${sid}/redo`); }
    save(sid, body) { return this.api.post(`/modeller/${sid}/save`, body); }
    autosave(sid) { return this.api.post(`/modeller/${sid}/autosave`); }
    exportFile(sid, body) { return this.api.post(`/modeller/${sid}/export`, body); }
    check(sid, body = {}) { return this.api.post(`/modeller/${sid}/check`, body); }
    send(sid, body) { return this.api.post(`/modeller/${sid}/send`, body); }
    resync(body) { return this.api.post("/modeller/resync", body); }
    importProfile(sid, body) { return this.api.post(`/modeller/${sid}/import_profile`, body); }
    refreshProfile(sid, body) { return this.api.post(`/modeller/${sid}/refresh_profile`, body); }
    sketchToProfiler(sid, body) { return this.api.post(`/modeller/${sid}/sketch_to_profiler`, body); }
    sectionToProfiler(sid, body) {
        return this.api.post(`/modeller/${sid}/section_to_profiler`, body);
    }
    assistant(sid) { return this.api.get(`/modeller/${sid}/assistant`); }
    ask(sid, request) { return this.api.post(`/modeller/${sid}/assistant`, { request }); }
    approve(sid, pid, expectedRevision) { return this.api.post(`/modeller/${sid}/assistant/${pid}/approve`, expectedRevision === undefined ? {} : { expected_revision: expectedRevision }); }
    reject(sid, pid) { return this.api.post(`/modeller/${sid}/assistant/${pid}/reject`, {}); }
    library() { return this.api.get("/modeller/library"); }
    close(sid, discard) { return this.api.post(`/modeller/${sid}/close`, { discard }); }
}
