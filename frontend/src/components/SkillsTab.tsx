import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
} from "react";

import type { components } from "../api/generated";
import {
  createSkill,
  deleteSkill,
  exportSkillMarkdown,
  fetchSkills,
  importSkillMarkdown,
  updateSkill,
  type SkillDTO,
} from "../api/skillsClient";
import { ApiError } from "../api/sourcesClient";
import { useLocale, type Locale } from "../i18n";
import { formatTimestampTr } from "../lib/format";
import { formatSkillErrorMessage } from "../lib/recordView";
import {
  AlertOctagonIcon,
  CheckCircleIcon,
  FileTextIcon,
  PlusIcon,
} from "./Icons";
import { Reveal } from "./Reveal";

type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

export interface SkillsTabProps {
  readonly radars?: readonly RadarSummaryDTO[];
  readonly now?: Date;
}

/**
 * Suggest a clean lowercase ASCII slug from a Skill name, transliterating Turkish letters (m4).
 */
export function suggestSkillSlug(name: string): string {
  const transliterated = name
    .replace(/Ç/g, "c")
    .replace(/ç/g, "c")
    .replace(/Ğ/g, "g")
    .replace(/ğ/g, "g")
    .replace(/İ/g, "i")
    .replace(/I/g, "i")
    .replace(/ı/g, "i")
    .replace(/Ö/g, "o")
    .replace(/ö/g, "o")
    .replace(/Ş/g, "s")
    .replace(/ş/g, "s")
    .replace(/Ü/g, "u")
    .replace(/ü/g, "u")
    .toLowerCase();

  const slug = transliterated
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^[^a-z0-9]+/, "")
    .replace(/-+/g, "-")
    .replace(/[-_]+$/, "")
    .slice(0, 64);

  return slug;
}

function parseTagsInput(raw: string): string[] {
  return raw
    .split(/[,\s]+/)
    .map((item) => item.trim().toLowerCase())
    .filter((item) => item.length > 0);
}

export function SkillsTab({ radars = [], now }: SkillsTabProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;

  const addNameId = useId();
  const addSlugId = useId();
  const addDescId = useId();
  const addScopeId = useId();
  const addTagsId = useId();
  const addInstrId = useId();
  const addEnabledId = useId();
  const importMdId = useId();
  const importScopeId = useId();
  const errorId = useId();

  const [skills, setSkills] = useState<readonly SkillDTO[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [invalidSkillFields, setInvalidSkillFields] = useState<{
    readonly name?: boolean;
    readonly slug?: boolean;
    readonly instructions?: boolean;
    readonly importMd?: boolean;
  } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Create form state
  const [newName, setNewName] = useState("");
  const [newSlug, setNewSlug] = useState("");
  const [slugTouched, setSlugTouched] = useState(false);
  const [newDesc, setNewDesc] = useState("");
  const [newScopeRadarId, setNewScopeRadarId] = useState("");
  const [newTags, setNewTags] = useState("");
  const [newInstructions, setNewInstructions] = useState("");
  const [newEnabled, setNewEnabled] = useState(true);
  const [creating, setCreating] = useState(false);

  // Import Markdown form state
  const [importOpen, setImportOpen] = useState(false);
  const [importMarkdownText, setImportMarkdownText] = useState("");
  const [importScopeRadarId, setImportScopeRadarId] = useState("");
  const [importing, setImporting] = useState(false);

  // Edit inline state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editSlug, setEditSlug] = useState("");
  const [editDesc, setEditDesc] = useState("");
  const [editScopeRadarId, setEditScopeRadarId] = useState("");
  const [editTags, setEditTags] = useState("");
  const [editInstructions, setEditInstructions] = useState("");
  const [editEnabled, setEditEnabled] = useState(true);
  const [savingEdit, setSavingEdit] = useState(false);

  // Export preview state
  const [exportById, setExportById] = useState<Record<string, string>>({});
  const [exportingId, setExportingId] = useState<string | null>(null);

  // Delete two-step confirm state
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const loadSkills = useCallback((signal?: AbortSignal): void => {
    setLoading(true);
    setError(null);
    void fetchSkills({}, signal)
      .then((res) => {
        if (!signal?.aborted) {
          setSkills(res.items);
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (signal?.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatSkillErrorMessage(status, detail, localeRef.current));
        setLoading(false);
      });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadSkills(controller.signal);
    return () => controller.abort();
  }, [loadSkills]);

  useEffect(() => {
    setNotice(null);
  }, [locale]);

  const radarNameById = (radarId: string | null): string => {
    if (!radarId) {
      return tx("Tüm çalışma alanı", "All workspace");
    }
    const found = radars.find((r) => r.radar_id === radarId);
    return found ? found.name : radarId;
  };

  const handleNameChange = (value: string): void => {
    setNewName(value);
    if (invalidSkillFields !== null) setInvalidSkillFields(null);
    if (!slugTouched) {
      setNewSlug(suggestSkillSlug(value));
    }
  };

  const handleCreate = (event: FormEvent): void => {
    event.preventDefault();
    const trimmedName = newName.trim();
    const trimmedSlug = newSlug.trim();
    const trimmedInstructions = newInstructions.trim();
    if (!trimmedName || !trimmedSlug || !trimmedInstructions) {
      setInvalidSkillFields({
        name: !trimmedName,
        slug: !trimmedSlug,
        instructions: !trimmedInstructions,
      });
      setError(
        tx(
          "Ad, kısa ad (slug) ve talimatlar zorunludur.",
          "Name, slug, and instructions are required.",
        ),
      );
      return;
    }
    setCreating(true);
    setInvalidSkillFields(null);
    setError(null);
    setNotice(null);
    void createSkill({
      slug: trimmedSlug,
      name: trimmedName,
      description: newDesc.trim(),
      instructions: trimmedInstructions,
      tags: parseTagsInput(newTags),
      scope_radar_id: newScopeRadarId ? newScopeRadarId : null,
      enabled: newEnabled,
    })
      .then((created) => {
        setNewName("");
        setNewSlug("");
        setSlugTouched(false);
        setNewDesc("");
        setNewScopeRadarId("");
        setNewTags("");
        setNewInstructions("");
        setNewEnabled(true);
        setCreating(false);
        setNotice(
          tx(
            `"${created.name}" yeteneği kaydedildi.`,
            `Saved skill "${created.name}".`,
          ),
        );
        loadSkills();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setInvalidSkillFields({ slug: true });
        setError(formatSkillErrorMessage(status, detail, localeRef.current));
        setCreating(false);
      });
  };

  const handleImport = (event: FormEvent): void => {
    event.preventDefault();
    if (!importMarkdownText.trim()) {
      setInvalidSkillFields({ importMd: true });
      setError(
        tx(
          "İçe aktarılacak Markdown belgesini yapıştırın.",
          "Paste a Markdown skill document to import.",
        ),
      );
      return;
    }
    setImporting(true);
    setInvalidSkillFields(null);
    setError(null);
    setNotice(null);
    void importSkillMarkdown({
      markdown: importMarkdownText,
      scope_radar_id: importScopeRadarId ? importScopeRadarId : null,
    })
      .then((imported) => {
        setImportMarkdownText("");
        setImportScopeRadarId("");
        setImportOpen(false);
        setImporting(false);
        setNotice(
          tx(
            `"${imported.name}" Markdown belgesinden içe aktarıldı.`,
            `Imported skill "${imported.name}" from Markdown.`,
          ),
        );
        loadSkills();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setInvalidSkillFields({ importMd: true });
        setError(formatSkillErrorMessage(status, detail, localeRef.current));
        setImporting(false);
      });
  };

  const startEdit = (skill: SkillDTO): void => {
    setEditingId(skill.skill_id);
    setEditName(skill.name);
    setEditSlug(skill.slug);
    setEditDesc(skill.description ?? "");
    setEditScopeRadarId(skill.scope_radar_id ?? "");
    setEditTags((skill.tags ?? []).join(", "));
    setEditInstructions(skill.instructions);
    setEditEnabled(skill.enabled ?? true);
    setConfirmDeleteId(null);
    setError(null);
    setNotice(null);
  };

  const handleSaveEdit = (skillId: string): void => {
    setSavingEdit(true);
    setError(null);
    setNotice(null);
    void updateSkill(skillId, {
      slug: editSlug.trim(),
      name: editName.trim(),
      description: editDesc.trim(),
      instructions: editInstructions.trim(),
      tags: parseTagsInput(editTags),
      scope_radar_id: editScopeRadarId ? editScopeRadarId : null,
      enabled: editEnabled,
    })
      .then((updated) => {
        setEditingId(null);
        setSavingEdit(false);
        setExportById((prev) => {
          if (prev[skillId] === undefined) {
            return prev;
          }
          const next = { ...prev };
          delete next[skillId];
          return next;
        });
        setNotice(
          tx(
            `"${updated.name}" güncellendi.`,
            `Updated skill "${updated.name}".`,
          ),
        );
        loadSkills();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatSkillErrorMessage(status, detail, localeRef.current));
        setSavingEdit(false);
      });
  };

  const handleExport = (skillId: string): void => {
    if (exportById[skillId] !== undefined) {
      setExportById((prev) => {
        const next = { ...prev };
        delete next[skillId];
        return next;
      });
      return;
    }
    setExportingId(skillId);
    setError(null);
    void exportSkillMarkdown(skillId)
      .then((res) => {
        setExportById((prev) => ({ ...prev, [skillId]: res.markdown }));
        setExportingId(null);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatSkillErrorMessage(status, detail, localeRef.current));
        setExportingId(null);
      });
  };

  const handleCopyExport = (markdown: string): void => {
    if (typeof navigator !== "undefined" && navigator.clipboard) {
      void navigator.clipboard.writeText(markdown).then(
        () => {
          setNotice(
            tx("Markdown panoya kopyalandı.", "Markdown copied to clipboard."),
          );
        },
        () => {
          // Ignore clipboard denial in headless browsers.
        },
      );
    }
  };

  const handleDelete = (skillId: string): void => {
    setDeletingId(skillId);
    setError(null);
    setNotice(null);
    void deleteSkill(skillId)
      .then(() => {
        setConfirmDeleteId(null);
        setDeletingId(null);
        setExportById((prev) => {
          if (prev[skillId] === undefined) {
            return prev;
          }
          const next = { ...prev };
          delete next[skillId];
          return next;
        });
        setNotice(tx("Yetenek silindi.", "Skill deleted."));
        loadSkills();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatSkillErrorMessage(status, detail, localeRef.current));
        setDeletingId(null);
      });
  };

  return (
    <div className="settings-stack" data-skills-tab="true">
      {error ? (
        <div id={errorId} className="state-banner state-banner--danger" role="alert">
          <AlertOctagonIcon />
          <p className="state-banner-text">{error}</p>
        </div>
      ) : null}

      {notice ? (
        <div className="state-banner state-banner--ok" role="status">
          <CheckCircleIcon />
          <p className="state-banner-text">{notice}</p>
        </div>
      ) : null}

      <div className="settings-list" data-skills-list="true">
        {loading && skills.length === 0 ? (
          <p className="xray-muted">
            {tx("Yetenekler yükleniyor…", "Loading skills…")}
          </p>
        ) : skills.length === 0 ? (
          <p className="xray-muted">
            {tx(
              "Henüz yetenek yok. Örnek: “Son tarihi 14 günden az kalan bursları öne al.”",
              "No skills yet. Example: “Put scholarships that close within 14 days first.”",
            )}
          </p>
        ) : (
          skills.map((skill) => {
            const isEditing = editingId === skill.skill_id;
            const isConfirmingDelete = confirmDeleteId === skill.skill_id;
            const exportedMd = exportById[skill.skill_id];
            const editNameId = `skill-edit-name-${skill.skill_id}`;
            const editSlugId = `skill-edit-slug-${skill.skill_id}`;
            const editDescId = `skill-edit-desc-${skill.skill_id}`;
            const editScopeId = `skill-edit-scope-${skill.skill_id}`;
            const editTagsId = `skill-edit-tags-${skill.skill_id}`;
            const editInstrId = `skill-edit-instr-${skill.skill_id}`;
            const editEnabledId = `skill-edit-enabled-${skill.skill_id}`;

            return (
              <article
                key={skill.skill_id}
                className="list-item skill-card"
                data-skill-slug={skill.slug}
              >
                <div className="skill-card-head">
                  <div className="skill-card-title-group">
                    <h3 className="skill-card-title">{skill.name}</h3>
                    <div className="skill-card-meta">
                      <span
                        className={
                          skill.enabled
                            ? "mcp-status-chip mcp-status-chip--ok"
                            : "mcp-status-chip"
                        }
                      >
                        {skill.enabled
                          ? tx("Etkin", "Enabled")
                          : tx("Devre dışı", "Disabled")}
                      </span>
                      <span className="xray-chip">
                        {radarNameById(skill.scope_radar_id ?? null)}
                      </span>
                    </div>
                  </div>
                  <span className="xray-muted num">
                    {formatTimestampTr(skill.updated_at, now, locale)}
                  </span>
                </div>

                {skill.description ? (
                  <p className="skill-card-desc">{skill.description}</p>
                ) : null}

                {!isEditing ? (
                  <p className="skill-card-preview">{skill.instructions}</p>
                ) : null}

                {isEditing ? (
                  <div className="skill-edit-form">
                    <div className="settings-form-grid">
                      <div className="xray-field">
                        <label className="xray-label" htmlFor={editNameId}>
                          {tx("Yetenek adı", "Skill name")}
                        </label>
                        <input
                          id={editNameId}
                          type="text"
                          className="xray-input"
                          maxLength={120}
                          value={editName}
                          onChange={(e) => setEditName(e.target.value)}
                        />
                      </div>
                      <div className="xray-field">
                        <label className="xray-label" htmlFor={editSlugId}>
                          {tx("Kısa ad (slug)", "Slug")}
                        </label>
                        <input
                          id={editSlugId}
                          type="text"
                          className="xray-input"
                          maxLength={64}
                          value={editSlug}
                          onChange={(e) => setEditSlug(e.target.value)}
                        />
                      </div>
                    </div>

                    <div className="settings-form-grid">
                      <div className="xray-field">
                        <label className="xray-label" htmlFor={editDescId}>
                          {tx("Açıklama", "Description")}
                        </label>
                        <input
                          id={editDescId}
                          type="text"
                          className="xray-input"
                          maxLength={500}
                          value={editDesc}
                          onChange={(e) => setEditDesc(e.target.value)}
                        />
                      </div>
                      <div className="xray-field">
                        <label className="xray-label" htmlFor={editScopeId}>
                          {tx("Kapsam", "Scope")}
                        </label>
                        <select
                          id={editScopeId}
                          className="xray-select"
                          value={editScopeRadarId}
                          onChange={(e) => setEditScopeRadarId(e.target.value)}
                        >
                          <option value="">
                            {tx("Tüm çalışma alanı", "All workspace")}
                          </option>
                          {radars.map((radar) => (
                            <option key={radar.radar_id} value={radar.radar_id}>
                              {radar.name}
                            </option>
                          ))}
                        </select>
                      </div>
                    </div>

                    <div className="xray-field">
                      <label className="xray-label" htmlFor={editTagsId}>
                        {tx("Etiketler", "Tags")}
                      </label>
                      <input
                        id={editTagsId}
                        type="text"
                        className="xray-input"
                        value={editTags}
                        onChange={(e) => setEditTags(e.target.value)}
                      />
                    </div>

                    <div className="xray-field">
                      <label className="xray-label" htmlFor={editInstrId}>
                        {tx("Talimatlar (Markdown)", "Instructions (Markdown)")}
                      </label>
                      <textarea
                        id={editInstrId}
                        className="mcp-args-textarea"
                        rows={4}
                        maxLength={4000}
                        value={editInstructions}
                        onChange={(e) => setEditInstructions(e.target.value)}
                      />
                    </div>

                    <div className="mcp-checkbox-row">
                      <input
                        id={editEnabledId}
                        type="checkbox"
                        checked={editEnabled}
                        onChange={(e) => setEditEnabled(e.target.checked)}
                      />
                      <label className="xray-label" htmlFor={editEnabledId}>
                        {tx("Yetenek etkin", "Skill enabled")}
                      </label>
                    </div>

                    <div className="skills-form-actions">
                      <button
                        type="button"
                        className="btn primary"
                        disabled={savingEdit}
                        onClick={() => handleSaveEdit(skill.skill_id)}
                      >
                        <span>
                          {savingEdit
                            ? tx("Kaydediliyor…", "Saving…")
                            : tx("Değişiklikleri kaydet", "Save changes")}
                        </span>
                      </button>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => setEditingId(null)}
                      >
                        <span>{tx("Vazgeç", "Cancel")}</span>
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="skill-card-actions">
                    <button
                      type="button"
                      className="btn"
                      onClick={() => startEdit(skill)}
                    >
                      <span>{tx("Düzenle", "Edit")}</span>
                    </button>

                    <button
                      type="button"
                      className="btn"
                      disabled={exportingId === skill.skill_id}
                      data-export-skill={skill.slug}
                      onClick={() => handleExport(skill.skill_id)}
                    >
                      <FileTextIcon />
                      <span>
                        {exportedMd !== undefined
                          ? tx("Önizlemeyi gizle", "Hide export")
                          : tx("Dışa aktar", "Export")}
                      </span>
                    </button>

                    {!isConfirmingDelete ? (
                      <button
                        type="button"
                        className="btn danger"
                        onClick={() => setConfirmDeleteId(skill.skill_id)}
                      >
                        <span>{tx("Sil", "Delete")}</span>
                      </button>
                    ) : (
                      <div className="skill-delete-confirm">
                        <button
                          type="button"
                          className="btn danger"
                          disabled={deletingId === skill.skill_id}
                          onClick={() => handleDelete(skill.skill_id)}
                        >
                          <span>
                            {deletingId === skill.skill_id
                              ? tx("Siliniyor…", "Deleting…")
                              : tx("Silmeyi onayla", "Confirm delete")}
                          </span>
                        </button>
                        <button
                          type="button"
                          className="btn"
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          <span>{tx("Vazgeç", "Cancel")}</span>
                        </button>
                      </div>
                    )}
                  </div>
                )}

                {exportedMd !== undefined ? (
                  <div
                    className="skill-export-box"
                    data-skill-export-preview={skill.slug}
                  >
                    <pre className="mcp-result-pre">{exportedMd}</pre>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => handleCopyExport(exportedMd)}
                    >
                      <span>{tx("Panoya kopyala", "Copy Markdown")}</span>
                    </button>
                  </div>
                ) : null}
              </article>
            );
          })
        )}
      </div>

      <Reveal label={tx("Yeni yetenek ekle", "Add a skill")}>
      <form
        className="settings-form"
        data-skill-create-form="true"
        onSubmit={handleCreate}
      >
        <div className="settings-form-grid">
          <div className="xray-field">
            <label className="xray-label" htmlFor={addNameId}>
              {tx("Yetenek adı", "Skill name")}
            </label>
            <input
              id={addNameId}
              type="text"
              className="xray-input"
              maxLength={120}
              aria-invalid={invalidSkillFields?.name ? true : undefined}
              aria-describedby={error !== null && invalidSkillFields?.name ? errorId : undefined}
              value={newName}
              placeholder={tx(
                "ör. Burs Önceliklendirme",
                "e.g. Scholarship Priority",
              )}
              onChange={(e) => handleNameChange(e.target.value)}
            />
          </div>

          <div className="xray-field">
            <label className="xray-label" htmlFor={addSlugId}>
              {tx("Kısa ad (slug)", "Slug")}
            </label>
            <input
              id={addSlugId}
              type="text"
              className="xray-input"
              maxLength={64}
              aria-invalid={invalidSkillFields?.slug ? true : undefined}
              aria-describedby={error !== null && invalidSkillFields?.slug ? errorId : undefined}
              value={newSlug}
              placeholder="scholarship-priority"
              onChange={(e) => {
                setSlugTouched(true);
                setNewSlug(e.target.value);
                if (invalidSkillFields !== null) setInvalidSkillFields(null);
              }}
            />
          </div>
        </div>

        <div className="settings-form-grid">
          <div className="xray-field">
            <label className="xray-label" htmlFor={addDescId}>
              {tx("Kısa açıklama (isteğe bağlı)", "Short description (optional)")}
            </label>
            <input
              id={addDescId}
              type="text"
              className="xray-input"
              maxLength={500}
              value={newDesc}
              placeholder={tx(
                "Son tarihi yaklaşan ilanları öne çıkar",
                "Highlight upcoming deadlines first",
              )}
              onChange={(e) => setNewDesc(e.target.value)}
            />
          </div>

          <div className="xray-field">
            <label className="xray-label" htmlFor={addScopeId}>
              {tx("Kapsam", "Scope")}
            </label>
            <select
              id={addScopeId}
              className="xray-select"
              value={newScopeRadarId}
              onChange={(e) => setNewScopeRadarId(e.target.value)}
            >
              <option value="">
                {tx("Tüm çalışma alanı", "All workspace")}
              </option>
              {radars.map((radar) => (
                <option key={radar.radar_id} value={radar.radar_id}>
                  {radar.name}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="xray-field">
          <label className="xray-label" htmlFor={addTagsId}>
            {tx(
              "Etiketler (virgülle ayrılmış, en fazla 10)",
              "Tags (comma-separated, up to 10)",
            )}
          </label>
          <input
            id={addTagsId}
            type="text"
            className="xray-input"
            value={newTags}
            placeholder="grants, deadlines"
            onChange={(e) => setNewTags(e.target.value)}
          />
        </div>

        <div className="xray-field">
          <label className="xray-label" htmlFor={addInstrId}>
            {tx("Yetenek talimatları (Markdown)", "Skill instructions (Markdown)")}
          </label>
          <textarea
            id={addInstrId}
            className="mcp-args-textarea"
            rows={4}
            maxLength={4000}
            aria-invalid={invalidSkillFields?.instructions ? true : undefined}
            aria-describedby={error !== null && invalidSkillFields?.instructions ? errorId : undefined}
            value={newInstructions}
            placeholder={tx(
              "Son başvuru tarihi 14 günden az kalan bursları yüksek öncelik olarak işaretle.",
              "Flag scholarships closing within 14 days as high priority.",
            )}
            onChange={(e) => {
              setNewInstructions(e.target.value);
              if (invalidSkillFields !== null) setInvalidSkillFields(null);
            }}
          />
        </div>

        <div className="mcp-checkbox-row">
          <input
            id={addEnabledId}
            type="checkbox"
            checked={newEnabled}
            onChange={(e) => setNewEnabled(e.target.checked)}
          />
          <label className="xray-label" htmlFor={addEnabledId}>
            {tx("Yetenek etkin", "Skill enabled")}
          </label>
        </div>

        <div className="skills-form-actions">
          <button type="submit" className="btn primary" disabled={creating}>
            <PlusIcon />
            <span>
              {creating
                ? tx("Kaydediliyor…", "Saving…")
                : tx("Yetenek ekle", "Add skill")}
            </span>
          </button>

          <button
            type="button"
            className="btn"
            aria-expanded={importOpen}
            data-toggle-skill-import="true"
            onClick={() => setImportOpen((open) => !open)}
          >
            <FileTextIcon />
            <span>{tx("Markdown içe aktar", "Import Markdown")}</span>
          </button>
        </div>
      </form>

      {importOpen ? (
        <form
          className="settings-form"
          data-skill-import-form="true"
          onSubmit={handleImport}
        >
          <h2 className="xray-section-title">
            {tx("Markdown yetenek içe aktar", "Import Markdown skill")}
          </h2>

          <div className="xray-field">
            <label className="xray-label" htmlFor={importScopeId}>
              {tx("Kapsam", "Scope")}
            </label>
            <select
              id={importScopeId}
              className="xray-select"
              value={importScopeRadarId}
              onChange={(e) => setImportScopeRadarId(e.target.value)}
            >
              <option value="">
                {tx("Tüm çalışma alanı", "All workspace")}
              </option>
              {radars.map((radar) => (
                <option key={radar.radar_id} value={radar.radar_id}>
                  {radar.name}
                </option>
              ))}
            </select>
          </div>

          <div className="xray-field">
            <label className="xray-label" htmlFor={importMdId}>
              {tx(
                "YAML ön-bilgili Markdown belgesi (<= 8 KB)",
                "Markdown document with YAML frontmatter (<= 8 KB)",
              )}
            </label>
            <textarea
              id={importMdId}
              className="mcp-args-textarea"
              rows={7}
              spellCheck={false}
              aria-invalid={invalidSkillFields?.importMd ? true : undefined}
              aria-describedby={error !== null && invalidSkillFields?.importMd ? errorId : undefined}
              value={importMarkdownText}
              onChange={(e) => {
                setImportMarkdownText(e.target.value);
                if (invalidSkillFields !== null) setInvalidSkillFields(null);
              }}
            />
          </div>

          <div className="skills-form-actions">
            <button type="submit" className="btn primary" disabled={importing}>
              <span>
                {importing
                  ? tx("İçe aktarılıyor…", "Importing…")
                  : tx("Belgeyi içe aktar", "Import document")}
              </span>
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => setImportOpen(false)}
            >
              <span>{tx("Vazgeç", "Cancel")}</span>
            </button>
          </div>
        </form>
      ) : null}
      </Reveal>
    </div>
  );
}
