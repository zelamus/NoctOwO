# Fonts

The dashboard serves two variable fonts from this folder. They are vendored so
the web control centre works on a LAN with no internet access.

| File | Family | Upstream | License |
| --- | --- | --- | --- |
| `inter.woff2` | Inter, latin subset, weight 100 to 900 | https://github.com/rsms/inter | SIL Open Font License 1.1 |
| `jetbrains-mono.woff2` | JetBrains Mono, latin subset, weight 100 to 800 | https://github.com/JetBrains/JetBrainsMono | SIL Open Font License 1.1 |

Both files come from the Fontsource CDN (`fontsource/inter` and
`fontsource/jetbrains-mono`), variable weight, latin subset.

The SIL Open Font License 1.1 allows bundling and serving. Keep this file with
the fonts. A page uses them through `--sans` and `--mono` in the base
stylesheet. Do not add a second copy under another name.
