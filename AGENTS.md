# Project instructions

- Read `WIPRO_PROJECT_SPEC.md` before changing the project. Use it as the master specification.
- Keep work within the approved milestone. Update `PROGRESS.md` with checks and open items before handing off a milestone.
- Use the project `.venv`, bind the development server to loopback, and keep the repository local until the user approves sharing.
- Keep Gemini credentials in the ignored `.env`. Keep credentials, raw media, and transcripts out of logs. Use only free-tier services.
- Run the offline test suite with `.venv/bin/python -m pytest -q`. Gemini Live verification requires explicit opt-in and a key from a free-tier project with billing disabled.
