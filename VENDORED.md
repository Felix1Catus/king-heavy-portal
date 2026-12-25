# Vendored browser files

Copied unchanged from the npm registry tarballs below (each checked against the registry's SHA-512
integrity value). No Node, no build step, no CDN. CI runs:

```bash
grep -E '^[0-9a-f]{64}  ' VENDORED.md | sha256sum --check --strict
```

| library | version | licence | tarball |
|---|---|---|---|
| Vue (runtime-only build) | 3.5.48 | MIT | https://registry.npmjs.org/vue/-/vue-3.5.48.tgz |
| @vue-flow/core | 1.48.2 | MIT | https://registry.npmjs.org/@vue-flow/core/-/core-1.48.2.tgz |
| htmx | 2.0.11 | 0BSD | https://registry.npmjs.org/htmx.org/-/htmx.org-2.0.11.tgz |

```
1bb85cc9b13b81ef41c81c51866172fc345e0503c86726a6755b796590b70175  apps/flows/static/flows/vendor/LICENSE.vue
102b29fe1db781aaad7c28e4ac4f20de288781ac5cd06936099be15a473c1794  apps/flows/static/flows/vendor/LICENSE.vue-flow
fdf470cad60025356057e92fb8e478d340d9d5dc2e641479d5fcdad7b38fd8d8  apps/flows/static/flows/vendor/style.css
6b211444f945ff146574e19141ece0c93d89c60437e469a1065e84d8f2b2c762  apps/flows/static/flows/vendor/theme-default.css
92cd354fac92f7a998565c40d6e3b59d9031dfc56db4d393a524cdb57cf27edc  apps/flows/static/flows/vendor/vue-flow-core.iife.js
b93c5446c81308ef57e527a3195987ab739e401ea11ce41217c71665f9c74b7a  apps/flows/static/flows/vendor/vue.runtime.global.prod.js
d3d2456f76414f2456104660ebd65aff1c04cd7966b942bdabd63f3cdb316a38  apps/chat/static/chat/vendor/LICENSE.htmx
d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717  apps/chat/static/chat/vendor/htmx.min.js
```
