# © 2025 HEAL-AI. All Rights Reserved.
"""Shared prompt + lookup for Quick Find and Care Team."""

from __future__ import annotations

import re

import requests

CATEGORIES = [
    "Food assistance",
    "Housing or shelter",
    "Medical care",
    "Dental care",
    "Mental health support",
    "Legal aid",
    "Employment services",
    "Addiction recovery",
    "Transportation assistance",
    "Elder care",
    "Other",
]

POPULATION_OPTIONS = [
    "Senior",
    "Medically complex",
    "Substance use",
    "Mental health diagnosis",
    "Women-specific programs",
    "Men-specific programs",
    "LGBTQ+ affirming",
]

COVERAGE_OPTIONS = [
    "Medicaid",
    "Medicare",
    "Dual eligible (Medicare + Medicaid)",
    "Uninsured / self-pay",
    "VA",
    "Private / other",
]

LANGUAGES = [
    "English",
    "Spanish",
    "Arabic",
    "Bengali",
    "French",
    "Mandarin",
    "Hindi",
]

NO_MORE_PHRASES = (
    "no additional appropriate services found",
    "no appropriate services found",
)


def parse_resource_names(text: str, limit: int | None = None) -> list[str]:
    names: list[str] = []
    for line in (text or "").splitlines():
        m = re.match(r"^\s*(?:\d+[.)]|[-*])\s+\*?\*?(.+?)\*?\*?\s*$", line.strip())
        if not m:
            continue
        name = m.group(1).strip().split("—")[0].split(" - ")[0].split(":")[0].strip()
        name = name.replace("**", "").strip()
        if 2 < len(name) < 120 and name not in names:
            names.append(name)
        if limit and len(names) >= limit:
            break
    return names


def is_no_more_results(text: str) -> bool:
    lowered = (text or "").strip().lower()
    return any(phrase in lowered for phrase in NO_MORE_PHRASES)


def append_search_results(existing: str, new: str) -> tuple[str, bool]:
    if is_no_more_results(new):
        return existing, False
    if not (existing or "").strip() or is_no_more_results(existing):
        return new.strip(), True
    return existing.rstrip() + "\n\n--- Additional options ---\n\n" + new.strip(), True


def build_prompt(
    category: str,
    zip_code: str,
    constraints: str | None = None,
    language: str = "English",
    count: int = 5,
    exclude_orgs: list[str] | None = None,
) -> str:
    extra = ""
    if constraints:
        extra = f"""
Eligibility constraints (prefer programs that actually serve this person; skip listings that would not take them):
{constraints}
If a listing is only a partial fit, say so in one short clause.
"""
    language_instruction = (
        f"Translate the output into {language}."
        if language and language != "English"
        else "Present the output in English."
    )

    exclude_block = ""
    if exclude_orgs:
        listed = "\n".join(f"- {name}" for name in exclude_orgs if name.strip())
        exclude_block = f"""
Already listed — do NOT repeat these organizations:
{listed}

Return up to {count} additional unique, verifiable services not in the list above.
If you cannot find any more verified local services beyond those already listed, respond with exactly:
"No additional appropriate services found."
Do NOT invent, guess, or substitute organizations to fill the list. Be explicit when the local options are exhausted.
"""
        count_line = f"Return up to {count} additional unique, verifiable services"
    else:
        count_line = f"Return exactly {count} unique, verifiable services"

    return f"""You are acting as a clinical social work assistant helping a healthcare provider identify free or low-cost hyperlocal community resources for vulnerable adults.

{count_line} that provide assistance in the category of **{category}**, specifically located in **ZIP Code {zip_code}** (and surrounding neighborhoods if necessary).
{extra}{exclude_block}
Requirements:
- Only include local or regional nonprofits, public agencies, health systems, or government-run services.
- Each entry must include: Service Name, One-sentence description, Contact Info (Address with ZIP, phone if available, website if available)

Strict Guidelines:
- Avoid listing national hotlines or broad advice like "try local churches."
- Do not list duplicate organizations.
- Do not invent eligibility. If you are unsure a program matches the constraints, note that the caller should confirm.
- Do not invent organizations. Only list services you can reasonably verify exist locally.
- If no services are found, return: "No appropriate services found."
- {language_instruction}

Present results as a clean numbered list, readable for both patients and care staff."""


def format_constraints(population: list[str], coverage: list[str]) -> str | None:
    bits = []
    if population:
        bits.append("Population / clinical context: " + "; ".join(population))
    if coverage:
        bits.append("Coverage: " + "; ".join(coverage))
    return " | ".join(bits) if bits else None


def fetch_resources(prompt: str) -> str:
    messages = [{"role": "user", "content": prompt}]
    try:
        response = requests.post(
            "https://ai-resource-guide.fly.dev/chat",
            json={"messages": messages},
            timeout=45,
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        raise RuntimeError(f"Failed to get response: {e}")


def get_resources_from_gpt(prompt: str) -> str:
    try:
        import streamlit as st

        return st.cache_data(ttl=3600, show_spinner=False)(fetch_resources)(prompt)
    except Exception:
        return fetch_resources(prompt)
