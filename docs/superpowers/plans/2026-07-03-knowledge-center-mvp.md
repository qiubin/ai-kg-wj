# Knowledge Center MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a visible knowledge-center MVP in `zoe-cdss-knowledge` that stores configurable knowledge/graph templates, parses uploaded documents into knowledge items and graph data, indexes them, and exposes a UI for viewing and searching generated data.

**Architecture:** Add backend tables and services for templates, generated knowledge sections, graph nodes, and graph relationships. Reuse the existing document parser, chunker, embedding client, and vector service for indexing, with a deterministic local extraction fallback so the feature works without an LLM. Add a frontend page that manages templates, runs extraction, and displays generated knowledge/graph/search results.

**Tech Stack:** FastAPI, SQLite, Pydantic, existing Chroma/local vector adapter, React, TypeScript, Ant Design.

---

### Task 1: Backend Contract Tests

**Files:**
- Create: `backend/tests/test_knowledge_center.py`
- Modify: `backend/app/db/database.py`

- [ ] Write failing tests for saving templates, extracting a sample document into knowledge and graph rows, and searching generated content.
- [ ] Run `python -m unittest tests.test_knowledge_center` and verify imports or missing APIs fail.

### Task 2: Backend Data Model And Services

**Files:**
- Modify: `backend/app/db/database.py`
- Create: `backend/app/schemas/knowledge.py`
- Create: `backend/app/services/knowledge_center_service.py`
- Create: `backend/app/api/knowledge.py`
- Modify: `backend/app/api/deps.py`
- Modify: `backend/app/main.py`

- [ ] Add SQLite tables for templates, generated knowledge, sections, graph nodes, graph relationships, and extraction jobs.
- [ ] Add service methods for template save/list, extraction, generated data listing, detail lookup, and search.
- [ ] Add `/api/knowledge/*` routes.
- [ ] Run backend unit tests and compile.

### Task 3: Frontend Knowledge Center Page

**Files:**
- Create: `frontend/src/api/knowledge.ts`
- Modify: `frontend/src/types/index.ts`
- Create: `frontend/src/pages/KnowledgeCenter.tsx`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/components/AppLayout.tsx`

- [ ] Add API client functions for templates, extraction, generated data, and search.
- [ ] Add a single Knowledge Center page for template JSON editing, document selection, extraction, generated knowledge/graph display, and search.
- [ ] Add navigation entry and route.
- [ ] Run `npm run build`.

### Task 4: Verification

**Files:**
- Existing backend and frontend files.

- [ ] Run `python -m unittest tests.test_knowledge_center`.
- [ ] Run `python -m compileall app scripts`.
- [ ] Run `npm run build`.
