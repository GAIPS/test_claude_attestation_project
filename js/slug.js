exports.slug = (text) => text.toLowerCase().replace(/\p{P}/gu, '').trim().split(/\s+/).join('-');
