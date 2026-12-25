const test = require('node:test'), assert = require('node:assert'), { slug } = require('./slug.js');

test('slug', () => assert.equal(slug('Hello  Big World'), 'hello-big-world'));

test('slug removes punctuation', () => assert.equal(slug('  Hello, "World"! (It\'s fine?) '), 'hello-world-its-fine'));
