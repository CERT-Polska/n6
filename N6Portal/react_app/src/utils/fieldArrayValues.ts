export type FieldArrayValue = Record<'value', string>;

export const normalizeFieldArrayValue = (value: string): string => {
  const normalizedValue = value.trim();
  return normalizedValue === '__:__' ? '' : normalizedValue;
};

export const normalizeFieldArrayValues = (values: FieldArrayValue[] = []): FieldArrayValue[] =>
  values.map(({ value }) => ({ value: normalizeFieldArrayValue(value) })).filter(({ value }) => value !== '');

export const areFieldArrayValuesEqual = (first: string, second: string, caseSensitive = true): boolean => {
  const normalizedFirst = normalizeFieldArrayValue(first);
  const normalizedSecond = normalizeFieldArrayValue(second);

  return caseSensitive
    ? normalizedFirst === normalizedSecond
    : normalizedFirst.toLowerCase() === normalizedSecond.toLowerCase();
};
