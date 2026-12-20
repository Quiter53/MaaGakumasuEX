import type { FullConfig } from '@nekosu/maa-tools'

const config: FullConfig = {
  cwd: import.meta.dirname,
  interfacePath: 'assets/interface.json',
  maaVersion: '5.13.0',
  check: {
    override: {
      'dynamic-image': 'ignore',
    },
  },
}

export default config
