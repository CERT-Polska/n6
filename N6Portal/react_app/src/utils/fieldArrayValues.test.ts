import { areFieldArrayValuesEqual, normalizeFieldArrayValue, normalizeFieldArrayValues } from './fieldArrayValues';

describe('normalizeFieldArrayValue', () => {
  it('trims surrounding whitespace', () => {
    expect(normalizeFieldArrayValue('  example.com  ')).toBe('example.com');
  });

  it('converts an empty time mask to an empty value', () => {
    expect(normalizeFieldArrayValue('__:__')).toBe('');
  });

  it('preserves non-empty values', () => {
    expect(normalizeFieldArrayValue('08:30')).toBe('08:30');
  });
});

describe('normalizeFieldArrayValues', () => {
  it('trims values and removes empty entries', () => {
    expect(
      normalizeFieldArrayValues([
        { value: '  first ' },
        { value: '' },
        { value: '   ' },
        { value: '__:__' },
        { value: 'second' }
      ])
    ).toEqual([{ value: 'first' }, { value: 'second' }]);
  });

  it('returns an empty array when no values are provided', () => {
    expect(normalizeFieldArrayValues()).toEqual([]);
  });
});

describe('areFieldArrayValuesEqual', () => {
  it('compares trimmed values case-sensitively by default', () => {
    expect(areFieldArrayValuesEqual(' example.com ', 'example.com')).toBe(true);
    expect(areFieldArrayValuesEqual('Example.com', 'example.com')).toBe(false);
  });

  it('compares trimmed values case-insensitively when requested', () => {
    expect(areFieldArrayValuesEqual(' Example.com ', 'example.com', false)).toBe(true);
  });

  it('considers two normalized empty values equal', () => {
    expect(areFieldArrayValuesEqual('  ', '__:__')).toBe(true);
  });
});
