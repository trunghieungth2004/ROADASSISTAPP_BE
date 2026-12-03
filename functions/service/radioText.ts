const normalise = (value: string): string =>
  value
    .toLowerCase()
    .replace(/đ/g, "d")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();

const containsTerm = (text: string, term: string): boolean =>
  ` ${text} `.includes(` ${term} `);

export {normalise, containsTerm};
