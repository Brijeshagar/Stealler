# STEALLER User Guide

STEALLER helps you build a private personal library from articles and YouTube videos, ask grounded questions with exact quotes, and brainstorm, rate, refine, and bookmark practical ideas—all running locally on your computer.

---

## 1. Starting and stopping STEALLER

### Start STEALLER on Windows
1. Double-click **`Start STEALLER.cmd`** in the STEALLER folder (or run `.\start-stealler.ps1` in PowerShell).
2. Wait briefly while STEALLER checks that Ollama (`qwen3:8b`) is ready, starts the local backend, and opens the workspace in your browser at **http://127.0.0.1:5173/**.
3. Look at the bottom-left sidebar indicator—when it shows **Ready to use**, you can start asking questions or adding sources.

### Stop STEALLER
Run **`stop-stealler.ps1`** (or `powershell -ExecutionPolicy Bypass -File .\stop-stealler.ps1`) to shut down the services started by the launcher cleanly without touching unrelated programs.

---

## 2. Adding knowledge sources

You can save public webpage articles or YouTube videos (with captions) into **My Library** in two simple ways:

- **From My Library:**
  1. Click **My Library** in the left sidebar.
  2. Click **＋ Add Source**, paste a webpage URL (for example `https://www.iana.org/help/example-domains`) or YouTube link (`watch`, `youtu.be`, or `Shorts`), and submit.
  3. Wait for confirmation that your source is saved and ready for questions. Clicking **＋ Add Source** only stores and indexes your source—it does not send anything to the AI model.
- **Directly in Chat or Idea Studio:**
  - Paste a webpage or YouTube URL into the message box by itself to save it, or include URLs alongside your question—STEALLER saves and indexes each link first, then answers your question.

Click any item in **My Library** to inspect its versions, preview its saved text, edit its title, or permanently delete it from your library.

---

## 3. Choosing which sources STEALLER uses

By default, **Chat** and **Idea Studio** search everything in your library (**Use entire library**). To focus on specific sources:

- **From the composer:**
  1. Click the source bar above the text box (**Use entire library · All**) to expand the source picker.
  2. Switch to **Choose sources**, search by title or type, and check the sources you want.
  3. Selected sources appear as removable pills/chips above the box. If you leave **Choose sources** empty with zero checked sources, STEALLER prevents sending until you pick at least one source or switch back to **Use entire library**.
- **From My Library (drag-and-drop or click):**
  - **Drag and drop:** Drag a source card from **My Library** onto the source drop zone above the message box.
  - **Click / Keyboard / Mobile:** Click **Use in Idea Studio** or **Select source** on any source card in **My Library**.

---

## 4. Asking questions in Chat

1. Select **Chat** in the left sidebar (or start **＋ New conversation**).
2. Type your question and press **Enter** (use **Shift+Enter** for a new line).
3. While waiting, an elapsed timer shows how long STEALLER has been working. You can click **Stop waiting** anytime if you want to cancel waiting.
4. Read the answer, then click any inline citation badge (such as **E1** or **E2**):
   - The **Sources used** panel opens automatically on the right and highlights the exact quoted passage from your saved source—including clickable YouTube timestamps that jump straight to that moment in the video.
   - If your saved sources do not support an answer, STEALLER says so honestly instead of guessing.

---

## 5. Generating and comparing ideas in Idea Studio

1. Select **Idea Studio** in the left sidebar.
2. Ask STEALLER to propose ideas around a goal or topic supported by your library.
3. STEALLER displays ranked idea cards showing:
   - Overall rank (`#1`, `#2`, ...) and decision-support score out of `5`.
   - Individual meters for **Originality**, **Ease of implementation**, and **Potential impact**.
   - Expandable **Rationale & evaluation**, **Evidence** (exact source quotes), and **Ranking calculation** sections so you can always see why a score was assigned.
   - Remember: AI scores help you compare options—they are not an automatic guarantee of the best real-world choice.

---

## 6. Rating, tagging, and commenting on ideas

Inside **Idea Studio**, every idea card (and every refined revision) includes a **Your feedback (Separate from AI scores)** box:
- Click **1 to 5 stars** to set your personal rating.
- Click quick feedback tags such as **Good potential**, **Needs detail**, **Needs originality**, **Too complex**, **Too expensive**, or **Not relevant**.
- Write notes in the comment box (up to 2,000 characters) and click **Save feedback**.
- Your personal ratings never overwrite the AI scores, stay saved when you refresh or switch chats, and can be edited or cleared later.

---

## 7. Improving an idea and comparing versions

When an idea is promising but needs changes:
1. Click **Improve idea** on an idea card.
2. Add optional instructions (for example, *"Make this doable in a 5-minute solo routine without extra gear"*) and choose whether to reuse the idea's original sources or pick new ones.
3. Click **Generate improved version**. STEALLER generates **one** new revision using the original idea, your saved stars/tags/comments, your new instructions, and verified source passages.
4. Use the version tabs (**v1**, **v2**, ...) inside **Improved versions** to inspect each revision alongside a side-by-side **Original vs Revision** comparison, its citations, and how the score changed. You can click **Refine further** on any revision to iterate again.

---

## 8. Saving and revisiting ideas in Saved Ideas

Keep your strongest original ideas and refined versions in one dedicated place:
1. Click **Save idea** (on an original card) or **Save revision** (on a refined revision card). The button changes to **Saved ✓** / **Saved revision ✓**.
2. Open **Saved Ideas** from the left sidebar to browse all bookmarked ideas across every session.
3. Inside **Saved Ideas**, you can:
   - **Search** by title, feedback, or original question.
   - **Sort** by newest/oldest saved, highest/lowest AI score, or highest/lowest personal star rating.
   - Click **Open conversation & revisions** to jump right back to the original discussion and revision history.
   - Click **Remove bookmark** to remove the item from **Saved Ideas** without deleting the original idea or conversation.
   - Even if you later delete the original conversation from **Conversation History**, your bookmarked card remains preserved in **Saved Ideas** labeled **Original chat deleted**.

---

## 9. Managing Conversation History

- **Automatic titles:** New **Chat** and **Idea Studio** sessions start as `New conversation` and receive a short descriptive 3–7 word title after the first turn completes. Any title you set manually is preserved automatically.
- **Browsing & searching history:** Click any item under **Recent chats** in the sidebar (use **Show older** to load older sessions) or click **All history** to search conversations by title and page through results. The open conversation is highlighted in the sidebar and marked **Active** in **All history**.
- **Renaming & deleting safely:** Use the three-dot (`⋮`) menu next to any chat in the sidebar, inside **All history**, or in the top header to **Rename** inline (`Enter` to save, `Escape` to cancel) or **Delete** with confirmation. While a response or idea refinement is actively running, you can still browse, search, switch, or rename other conversations; deleting the actively running conversation is disabled until it finishes or you click **Stop waiting**.
- Deleting a conversation removes its messages and feedback, but **never deletes** sources in **My Library** or your **Saved Ideas** snapshots.
