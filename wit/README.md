# Vendored WIT

`phira-plugin.wit` is a byte-for-byte copy of
`HyperSynapseNetwork/Phira-mp-plus` at tag `v1.0.115`, matching the
`phira-plugin-sdk` git dependency pinned in `plugin/Cargo.toml`.

The plugin build reads this file through
`phira_plugin_sdk::wit_bindgen!("phira-plugin-v3")`, so the SDK version and the
WIT copy must come from the same tag. CI checks the copy against the pinned tag.

When bumping the SDK tag, update `plugin/Cargo.toml` and replace this file with
`wit/phira-plugin.wit` from the new tag in the same commit.
