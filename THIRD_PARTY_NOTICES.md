# Third-Party Notices

Machine-learning models used by Danish Listening Studio. They are not distributed with this repository: each is downloaded explicitly by the user, at a pinned revision, and verified by SHA-256 before use.

## Translation: OPUS-MT

- **Model:** [`Helsinki-NLP/opus-mt-tc-big-gmq-en`](https://huggingface.co/Helsinki-NLP/opus-mt-tc-big-gmq-en), revision `b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380`
- **Authors:** Language Technology Research Group at the University of Helsinki (Helsinki-NLP)
- **Licence:** [Creative Commons Attribution 4.0 International (CC-BY-4.0)](https://creativecommons.org/licenses/by/4.0/)
- **Changes:** none. The model is used unmodified for inference.
- **Citation:** Jörg Tiedemann and Santhosh Thottingal (2020), "OPUS-MT — Building open translation services for the World", *Proceedings of the 22nd Annual Conference of the European Association for Machine Translation (EAMT)*.

**Attribution requirement:** wherever the application shows English translations, it must show this credit, or link to this notice:

> Translations by OPUS-MT (Helsinki-NLP), licensed under CC-BY-4.0.

The web app shows this credit, with links to OPUS-MT and the licence, in the footer of every page.

## Translation of corrected sentences: M2M100 on Cloudflare Workers AI

- **Model:** `@cf/meta/m2m100-1.2b`, Meta's [M2M100](https://huggingface.co/facebook/m2m100_1.2B) (1.2B parameters), hosted by Cloudflare Workers AI. It is not downloaded: the Worker calls it through its `AI` binding ([ADR 0012](docs/architecture/adr/0012-automatic-retranslation.md)).
- **Licence:** MIT.
- **Use:** only sentences whose Danish the owner corrected, and only when the owner left their English unchanged.

## Transcription: Whisper

- **Model:** [`mlx-community/whisper-medium-mlx`](https://huggingface.co/mlx-community/whisper-medium-mlx), revision `7fc08c4eac4c316526498f147dfdee6f6303f975`. This is an MLX conversion of OpenAI's Whisper Medium.
- **Original model:** [OpenAI Whisper](https://github.com/openai/whisper), released under the MIT License.
- **Optional fallback:** `mlx-community/whisper-small-mlx`, from the same source and under the same licence.

Translations and transcripts are machine-generated and can contain errors.
