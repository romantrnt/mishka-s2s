# Word game: announced rules and private state

The introductory speech determines the actual rule, rather than an LLM deciding
whether a child's answer is legal:

- Every age accepts dictionary-known, unambiguous common nouns from different
  categories: objects, transport, food, animals and other ordinary words. The
  child's word is not restricted to Mishka's own small response bank.
- Current working ages 1–3 and 4–5 alternate words without a letter constraint.
  Ages 6–7 retain the existing last-letter chain. Terminal Ь, Ъ and Ы are skipped;
  names and repeated lemmas are excluded. Legacy aliases 3–5 and 5–7 retain the
  corresponding alternating/chain mechanics.
- These age rules, turn limits and the exact response vocabulary are provisional
  working settings, not an approved final dictionary or age curriculum. This
  change removes the thematic restriction without redesigning those settings.

Thus `обезьяну` becomes `обезьяна`, and `зонтиком` becomes `зонтик` at every age.
In alternating mode a subsequent `слон` can be valid. In chain mode the next
word must start with the required letter. Uncertain ASR, negated alternatives,
ambiguous names and unknown words receive a short clarification without consuming
an accepted turn. Mishka's authored, bounded response bank and examples include
existing animal, food and object words. Alternating turns interleave these groups;
the letter chain retains its existing reply order. This is not a complete dictionary or a
limit on the child's categories.

The existing output validators, cancellation tokens and owned PCM queue still
apply to authored replies. No LLM invents the next word. A first PCM delivery
reserves a private pending state; it does not prove the word was heard. An
interrupted turn permits either continuation from the proposed word or correction
under the previous rule. A stale generation cannot commit either state.

Successful turns retain the existing age-specific 4/5/6-turn limits. A separate
24-word bound prevents repeated interrupted turns growing RAM indefinitely.
Natural completion and holding/releasing 7 restore the original caller; a game
opened from conversation returns to that conversation. Session reset discards
word state. Child words are not added to the journal or public snapshot.

## Dependencies and evidence

Install the project requirements in a dedicated environment, not a running
shared environment. `pymorphy3==2.0.6`, `pymorphy3-dicts-ru==2.4.417150.4580142`
are pinned; the engine's declared dependencies include `dawg2-python`.
If morphology cannot load, the game explains the limitation and retains button 7
and normal inactivity handling; it does not fall back to an unchecked LLM.

The installed dictionary package's METADATA identifies its Python code as MIT
and its dictionary data as Creative Commons Attribution-ShareAlike 3.0.
Preserve its distributed attribution/license metadata when packaging dependencies:
[dictionary project](https://github.com/no-plagiarism/pymorphy3-dicts),
[OpenCorpora](https://opencorpora.org/),
[CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/).
No dictionary binaries are vendored in this repository.

`tests/test_word_game_rules.py` exercises actual morphology, synthetic ASR and
the real application/validator/PCM-port path, including the current provisional age modes,
invalid/repeated input, interruption, natural return, held-button exit, bounded
RAM and a new visit. `tests/test_stage1_nested_game_integrity.py` checks caller
identity/history/budget and late callbacks. These do not establish real microphone,
human hearing or physical-board acceptance.
