# Print and sign the form

Run the private scripts from an applicant GUI session under the service account. Keep the case directory private to that account, with mode 0700. Install Python packages `python-docx` and `pypdfium2`. Put LibreOffice's `soffice` executable on the service PATH or set `AID_SOFFICE` to its absolute path. Install Swift command-line tools on macOS. On desktop Linux, use a Python interpreter with PyGObject, its Cairo bridge, and the GTK 3 and Poppler typelib packages.

After the applicant confirms form generation in Telegram, the private service calls `aid_print.prepare(job_dir, source, marker)`. Supply `AID_CONTACT_PHONE` in the service environment. Use the exact template marker stored in private configuration.

Check the revision with `python scripts/aid_print.py status JOB_DIR` then open the print dialog with `python scripts/aid_print.py print JOB_DIR`. Confirm with **Print**, sign the paper, and provide a readable PDF of the signed paper with `python scripts/aid_print.py register JOB_DIR --revision REVISION --scan /private/signed.pdf`. Confirm the revision corresponds to the form you signed. The broker reads the registered scan through `aid_print.signed_scan(job_dir)`. Registering a new form revision invalidates the previous registration.
