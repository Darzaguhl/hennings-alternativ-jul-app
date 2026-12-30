// https://docs.expo.dev/guides/using-eslint/
const { defineConfig } = require('eslint/config');
const expoConfig = require('eslint-config-expo/flat');

module.exports = defineConfig([
  expoConfig,
  {
    // New in the SDK 58 lint rules. It flags the usual «load when the screen opens» effects, so a warning, not an error.
    rules: { 'react-hooks/set-state-in-effect': 'warn' },
  },
  {
    ignores: ['dist/*'],
  },
]);
