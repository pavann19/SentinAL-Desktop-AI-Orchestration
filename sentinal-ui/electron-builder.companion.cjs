module.exports = {
  appId: 'com.sentinal.companion',
  productName: 'SentinAL Companion',
  directories: { output: 'release-companion' },
  files: ['dist/**/*', 'electron/**/*', 'package.json'],
  extraResources: [{ from: '../build/companion-dist/sentinal-companion', to: 'companion-backend' }],
  win: { target: ['nsis'], signAndEditExecutable: false },
  nsis: { oneClick: false, allowToChangeInstallationDirectory: true, createDesktopShortcut: true },
};
