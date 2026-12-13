from inbox_agent.imap_client import attachment_signals


def test_attachment_signals_identifies_requested_document_types():
    labels = attachment_signals([
        "Invoice-2026.pdf", "jane_resume.docx", "meeting-agenda.pdf", "action-required-sign.pdf",
    ])
    assert "Likely invoice (PDF)" in labels
    assert "Likely resume" in labels
    assert "Likely meeting document (PDF)" in labels
    assert "Action-required PDF" in labels


def test_attachment_signals_uses_filenames_only_and_deduplicates():
    assert attachment_signals(["invoice.pdf", "Invoice_2.PDF", "photo.jpg"]) == ["Likely invoice (PDF)"]
