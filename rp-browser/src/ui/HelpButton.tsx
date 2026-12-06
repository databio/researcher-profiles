/**
 * A round "?" button that opens a short explanation in a modal dialog.
 *
 * Uses the native <dialog>: Escape closes it, focus moves into it and back to
 * the button on close, and the page behind it is inert. A click on the
 * backdrop closes it too.
 */
import { useRef, type ReactNode } from "react";

interface Props {
  /** The dialog's heading; also names the button ("About Clusters"). */
  title: string;
  children: ReactNode;
}

export function HelpButton({ title, children }: Props) {
  const ref = useRef<HTMLDialogElement>(null);

  return (
    <>
      <button
        type="button"
        className="help-button"
        aria-label={title}
        title={title}
        onClick={() => ref.current?.showModal()}
      >
        ?
      </button>
      <dialog
        ref={ref}
        className="help-dialog"
        aria-label={title}
        onClick={(e) => {
          // The dialog box fills the element; a click outside it lands on the backdrop.
          if (e.target === ref.current) ref.current.close();
        }}
      >
        <div className="help-dialog__body">
          <h3 className="help-dialog__title">{title}</h3>
          {children}
          <div className="help-dialog__footer">
            <button type="button" className="btn btn--secondary" onClick={() => ref.current?.close()}>
              Close
            </button>
          </div>
        </div>
      </dialog>
    </>
  );
}
