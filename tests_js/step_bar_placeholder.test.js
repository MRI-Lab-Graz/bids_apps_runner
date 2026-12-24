import { describe, it, expect } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

// The page has <div id="stepBar">: until the bar is created, the browser answers
// window.stepBar with that element, so `window.stepBar?.refreshClient()` threw
// during start-up and the step bar was never created.
describe('window.stepBar before the step bar exists', () => {
    it('is not the #stepBar element', () => {
        document.body.innerHTML = '<div id="stepBar"></div><button id="saveBtn"></button>';
        loadScript('step_bar.js');
        loadScript('save_state.js');
        expect(window.stepBar).toBeNull();
        expect(() => saveState.refresh()).not.toThrow();
    });
});
