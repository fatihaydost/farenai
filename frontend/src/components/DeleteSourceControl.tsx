import { useEffect, useId, useState } from "react";

import { useLocale, tx } from "../i18n";

export interface DeleteSourceControlProps {
  readonly sourceId: string;
  readonly sourceName: string;
  readonly busy?: boolean;
  readonly onDelete: (sourceId: string) => Promise<boolean>;
}

/**
 * Two-step, in-page confirmation for deleting a monitored source with all of its history.
 * No browser `confirm()` dialog: the first click reveals what will be lost and a second button.
 */
export function DeleteSourceControl({
  sourceId,
  sourceName,
  busy = false,
  onDelete,
}: DeleteSourceControlProps) {
  const { locale } = useLocale();
  const descriptionId = useId();
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setConfirming(false);
    setDeleting(false);
    setFailed(false);
  }, [sourceId]);

  const disabled = busy || deleting;

  if (!confirming) {
    return (
      <section
        className="source-danger setting-row"
        aria-label={tx("Kaynağı sil", "Delete source", locale)}
      >
        <p className="setting-text">
          <span className="setting-name">
            {tx("Bu kaynağı bırak", "Stop watching this source", locale)}
          </span>
          <span className="setting-hint">
            {tx(
              "Kayıtlar ve değişiklik geçmişi de silinir.",
              "Its records and change history are deleted too.",
              locale,
            )}
          </span>
        </p>
        <button
          type="button"
          className="btn quiet explore-btn-danger"
          disabled={disabled}
          onClick={() => {
            setFailed(false);
            setConfirming(true);
          }}
        >
          {tx("Kaynağı sil", "Delete source", locale)}
        </button>
      </section>
    );
  }

  return (
    <section
      className="source-danger source-danger--confirming"
      aria-label={tx("Kaynağı sil", "Delete source", locale)}
    >
      <p id={descriptionId} className="source-danger-text">
        {tx(
          `“${sourceName}” ve tüm kayıtları, değişiklik geçmişi, özetleri ve çıkarıcı sürümleri kalıcı olarak silinir.`,
          `“${sourceName}” and all of its records, change history, briefs and extractor versions will be deleted permanently.`,
          locale,
        )}
      </p>
      {failed ? (
        <p className="source-danger-error" role="alert">
          {tx(
            "Kaynak silinemedi. Kontrol ya da onarım sürüyorsa bitmesini bekleyip yeniden deneyin.",
            "The source could not be deleted. If a check or repair is running, wait for it to finish and try again.",
            locale,
          )}
        </p>
      ) : null}
      <div className="source-danger-actions">
        <button
          type="button"
          className="btn primary source-danger-confirm"
          aria-describedby={descriptionId}
          disabled={disabled}
          aria-busy={deleting}
          onClick={() => {
            setDeleting(true);
            void onDelete(sourceId)
              .then((deleted) => {
                setFailed(!deleted);
                setDeleting(false);
              })
              .catch(() => {
                setFailed(true);
                setDeleting(false);
              });
          }}
        >
          {deleting
            ? tx("Siliniyor…", "Deleting…", locale)
            : tx("Kalıcı olarak sil", "Delete permanently", locale)}
        </button>
        <button
          type="button"
          className="btn"
          disabled={deleting}
          onClick={() => setConfirming(false)}
        >
          {tx("Vazgeç", "Cancel", locale)}
        </button>
      </div>
    </section>
  );
}
