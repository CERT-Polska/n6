import { FC, JSX, memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useFormContext, useFieldArray, Validate, useWatch } from 'react-hook-form';
import classnames from 'classnames';
import FormInput from 'components/forms/FormInput';
import FormTimeInput from 'components/forms/datePicker/TimeInput';
import CustomButton from 'components/shared/CustomButton';
import { validateTimeRequired } from 'components/forms/validation/validationSchema';
import { useTypedIntl } from 'utils/useTypedIntl';
import { areFieldArrayValuesEqual, normalizeFieldArrayValue, normalizeFieldArrayValues } from 'utils/fieldArrayValues';
import { TEditSettingsForm } from 'components/pages/editSettings/EditSettingsForm';
import { getUpdatedFields } from 'components/pages/editSettings/utils';
import { ReactComponent as RestoreIcon } from 'images/restore.svg';
import { ReactComponent as TrashDeleteButton } from 'images/delete.svg';
import { ReactComponent as PlusAddButton } from 'images/plus.svg';
import { IStepTwoForm } from 'components/pages/signUp/SignUpStepTwo';

export interface IProps {
  name: 'asns' | 'fqdns' | 'ip_networks' | 'notification_emails' | 'notification_times' | 'org_user_logins';
  label: string;
  entryFieldPlaceholder: string;
  header?: string;
  tooltip?: JSX.Element;
  validate?: Record<string, Validate<string>>;
  disabled?: boolean;
  timeInput?: boolean;
  defaultValues?: Record<'value', string>[];
  updatedValues?: Record<'value', string>[];
  duplicateCaseSensitive?: boolean;
}

type TDefaultFields = {
  notification_language: string;
  actual_name: string;
  asns_default?: string;
  fqdns_default?: string;
  ip_networks_default?: string;
  notification_emails_default?: string;
  notification_times_default?: string;
  org_user_logins_default?: string;
};

export type TFieldArray = (TDefaultFields & IStepTwoForm) | (TDefaultFields & TEditSettingsForm);

const CustomFieldArray: FC<IProps> = ({
  name,
  label,
  header,
  tooltip,
  disabled,
  validate,
  timeInput,
  defaultValues,
  updatedValues,
  entryFieldPlaceholder,
  duplicateCaseSensitive = true
}) => {
  const { control, setValue, trigger, getValues } = useFormContext<TFieldArray>();
  const { fields, append, insert, remove } = useFieldArray({ name, control });
  const { messages } = useTypedIntl();
  const currentFieldArrayValues = useWatch({ name, control }) ?? [];
  const [entryId, setEntryId] = useState<string>();

  const fieldRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const restoreFieldRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const timersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  const removingIdsRef = useRef<Set<string>>(new Set());
  const restoringIdsRef = useRef<Set<string>>(new Set());
  const pendingRestoreRef = useRef<{ index: number; value: string } | null>(null);
  const finalizingRef = useRef(false);
  const needsEntryRef = useRef(false);
  const initializationSnapshotRef = useRef<typeof fields | null>(null);
  const validatedEntryIdRef = useRef<string>();

  const baselineValues = useMemo(() => normalizeFieldArrayValues(defaultValues), [defaultValues]);
  const entryIndex = fields.findIndex(({ id }) => id === entryId);
  const entryName = entryIndex >= 0 ? (`${name}.${entryIndex}.value` as const) : undefined;
  const Field = timeInput ? FormTimeInput : FormInput;

  const latestRef = useRef({
    fields,
    entryId,
    baselineValues,
    validate,
    timeInput,
    duplicateCaseSensitive,
    disabled
  });

  latestRef.current = {
    fields,
    entryId,
    baselineValues,
    validate,
    timeInput,
    duplicateCaseSensitive,
    disabled
  };

  const schedule = useCallback((callback: () => void, delay: number) => {
    const timer = setTimeout(() => {
      timersRef.current.delete(timer);
      callback();
    }, delay);

    timersRef.current.add(timer);
  }, []);

  const clearAnimations = useCallback(() => {
    timersRef.current.forEach((timer) => clearTimeout(timer));
    timersRef.current.clear();
    removingIdsRef.current.clear();
    restoringIdsRef.current.clear();

    Object.values(fieldRefs.current).forEach((field) => field?.classList.remove('field-adding', 'field-removing'));
    Object.values(restoreFieldRefs.current).forEach((field) => field?.classList.remove('field-restoring'));
  }, []);

  useEffect(() => () => clearAnimations(), [clearAnimations]);

  useEffect(() => {
    if (disabled) return;
    if (!needsEntryRef.current && fields.some(({ id }) => id === entryId)) return;

    const values = getValues(name) ?? [];
    const emptyField = fields.find((_, index) => normalizeFieldArrayValue(values[index]?.value ?? '') === '');

    if (emptyField) {
      needsEntryRef.current = false;
      validatedEntryIdRef.current = undefined;
      setEntryId(emptyField.id);
      return;
    }

    if (initializationSnapshotRef.current === fields) return;

    initializationSnapshotRef.current = fields;
    append({ value: '' }, { shouldFocus: false });
  }, [append, disabled, entryId, fields, getValues, name]);

  const committedValues = normalizeFieldArrayValues(currentFieldArrayValues.filter((_, index) => index !== entryIndex));

  const sourceValues = updatedValues ? normalizeFieldArrayValues(updatedValues) : committedValues;
  const deletedFields = baselineValues
    .map(({ value }, baselineIndex) => ({ id: `${baselineIndex}`, value }))
    .filter(({ value }) => !sourceValues.some((field) => field.value === value));

  const updatedFields = getUpdatedFields(baselineValues, updatedValues);

  const shouldShowUpdateInfo = (value: string, index: number) => {
    const normalizedValue = normalizeFieldArrayValue(value);
    if (!normalizedValue) return false;

    return updatedValues
      ? updatedFields.some((field) => field.value === normalizedValue)
      : index >= baselineValues.length || !baselineValues.some((field) => field.value === normalizedValue);
  };

  const entryValidators = useMemo<Record<string, Validate<string>>>(
    () => ({
      entryValue: async (value) => {
        const normalizedValue = normalizeFieldArrayValue(value);
        if (!normalizedValue) return true;

        const current = latestRef.current;
        const currentEntryIndex = current.fields.findIndex(({ id }) => id === current.entryId);
        const matchesValue = (candidate: string) =>
          areFieldArrayValuesEqual(candidate, normalizedValue, current.duplicateCaseSensitive);

        const matchesBaseline = current.baselineValues.some(({ value }) => matchesValue(value));
        const matchesActiveValue = (getValues(name) ?? []).some(
          (field, index) => index !== currentEntryIndex && matchesValue(field.value)
        );

        if (matchesBaseline || matchesActiveValue) return 'validation_duplicateValue';

        const validators = current.validate ?? (current.timeInput ? validateTimeRequired : {});

        for (const validator of Object.values(validators)) {
          const result = await validator(normalizedValue);
          if (result !== true && result !== undefined) return result;
        }

        return true;
      }
    }),
    [getValues, name]
  );

  useEffect(() => {
    if (!disabled && entryName && validatedEntryIdRef.current === entryId) {
      void trigger(entryName);
    }
  }, [baselineValues, disabled, duplicateCaseSensitive, entryId, entryName, fields, trigger]);

  const trimEntry = () => {
    if (disabled || !entryName) return;

    validatedEntryIdRef.current = entryId;
    const value = getValues(entryName);
    const normalizedValue = normalizeFieldArrayValue(value);

    if (value !== normalizedValue) {
      setValue(entryName, normalizedValue, { shouldDirty: true });
    }
  };

  const resetFieldArrayValues = () => {
    if (disabled) return;

    clearAnimations();
    needsEntryRef.current = true;
    validatedEntryIdRef.current = undefined;

    setValue(name, [...baselineValues, { value: '' }], {
      shouldDirty: true,
      shouldValidate: true
    });
  };

  const handleAddBtn = async () => {
    if (disabled || !entryName || finalizingRef.current || needsEntryRef.current) return;

    finalizingRef.current = true;
    const originalEntryId = entryId;

    try {
      trimEntry();
      const value = getValues(entryName);
      const isValid = await trigger(entryName);
      const current = latestRef.current;
      const currentIndex = current.fields.findIndex(({ id }) => id === originalEntryId);

      if (
        !isValid ||
        !value ||
        current.disabled ||
        current.entryId !== originalEntryId ||
        currentIndex !== entryIndex ||
        getValues(entryName) !== value
      ) {
        return;
      }

      needsEntryRef.current = true;
      validatedEntryIdRef.current = undefined;
      append({ value: '' }, { shouldFocus: false });

      schedule(() => {
        if (!originalEntryId) return;

        const field = fieldRefs.current[originalEntryId];
        field?.classList.add('field-adding');
        schedule(() => field?.classList.remove('field-adding'), 220);
      }, 0);
    } finally {
      finalizingRef.current = false;
    }
  };

  const handleRemoveBtn = (id: string) => {
    if (disabled || removingIdsRef.current.has(id)) return;

    removingIdsRef.current.add(id);
    fieldRefs.current[id]?.classList.add('field-removing');

    schedule(() => {
      removingIdsRef.current.delete(id);
      if (latestRef.current.disabled) return;

      const index = latestRef.current.fields.findIndex((field) => field.id === id);
      if (index >= 0) remove(index);
    }, 100);
  };

  const hasActiveValue = (value: string) =>
    (getValues(name) ?? []).some((field) =>
      areFieldArrayValuesEqual(field.value, value, latestRef.current.duplicateCaseSensitive)
    );

  const getRowValue = (index: number, fallback: string): string =>
    getValues(`${name}.${index}.value` as const) ?? fallback;

  useEffect(() => {
    const pendingRestore = pendingRestoreRef.current;
    if (!pendingRestore) return;

    pendingRestoreRef.current = null;
    const rowName = `${name}.${pendingRestore.index}.value` as const;

    if (getValues(rowName) !== pendingRestore.value) {
      setValue(rowName, pendingRestore.value, { shouldDirty: true });
    }
  }, [fields, getValues, name, setValue]);

  const getCommittedRowValidators = (index: number): Record<string, Validate<string>> => ({
    ...(validate ?? {}),
    uniqueRow: (value) => {
      const normalizedValue = normalizeFieldArrayValue(value);
      if (!normalizedValue) return true;

      const isDuplicate = (getValues(name) ?? []).some(
        (field, otherIndex) =>
          otherIndex !== index &&
          areFieldArrayValuesEqual(field.value, normalizedValue, latestRef.current.duplicateCaseSensitive)
      );

      return isDuplicate ? 'validation_duplicateValue' : true;
    }
  });

  const handleRestoreButton = (id: string) => {
    const value = baselineValues[Number(id)]?.value;
    if (disabled || value === undefined || restoringIdsRef.current.has(id) || hasActiveValue(value)) return;

    restoringIdsRef.current.add(id);
    restoreFieldRefs.current[id]?.classList.add('field-restoring');

    schedule(() => {
      restoringIdsRef.current.delete(id);
      restoreFieldRefs.current[id]?.classList.remove('field-restoring');

      const current = latestRef.current;
      if (current.disabled || hasActiveValue(value)) return;

      const currentEntryIndex = current.fields.findIndex(({ id: fieldId }) => fieldId === current.entryId);
      const maximumIndex = currentEntryIndex >= 0 ? currentEntryIndex : current.fields.length;
      const insertionIndex = Math.min(Number(id), maximumIndex);

      pendingRestoreRef.current = { index: insertionIndex, value };
      insert(insertionIndex, { value }, { shouldFocus: false });
    }, 100);
  };

  const entryValue = entryIndex >= 0 ? (currentFieldArrayValues[entryIndex]?.value ?? '') : '';
  const showResetButton =
    normalizeFieldArrayValue(entryValue) !== '' || JSON.stringify(committedValues) !== JSON.stringify(baselineValues);

  useEffect(() => {
    deletedFields.forEach(({ id, value }) => {
      const restoreName = `missing_${name}_${id}` as never;
      if (getValues(restoreName) !== value) {
        setValue(restoreName, value as never, { shouldDirty: false });
      }
    });
  }, [deletedFields, getValues, name, setValue]);

  return (
    <>
      <div className="custom-field-array-header-wrapper">
        <div className="custom-field-array-header">{header}</div>
        {tooltip}
      </div>

      {fields.map((field, index) => {
        if (field.id === entryId) return null;

        const value = getRowValue(index, field.value);
        if (!normalizeFieldArrayValue(value)) return null;

        return (
          <div
            key={field.id}
            className={classnames('custom-field-array-wrapper mb-2 mb-sm-3', {
              'update-info': shouldShowUpdateInfo(value, index),
              'custom-field-array-disable': disabled,
              'custom-field-array-enable': !disabled
            })}
            ref={(element) => {
              fieldRefs.current[field.id] = element;
            }}
            data-testid={`${name}-field-${index}`}
          >
            <Field
              dataTestId={`${name}-input-${index}`}
              controlId={field.id}
              label={label}
              name={`${name}.${index}.value`}
              disabled
              defaultValue={value}
              validate={getCommittedRowValidators(index)}
              isFieldArray
              alwaysShowMask={false}
            />
            <CustomButton
              dataTestId={`${name}-trash-btn-${index}`}
              text=""
              icon={<TrashDeleteButton />}
              iconPlacement="center"
              variant=""
              className="custom-field-array-delete-button"
              disabled={disabled}
              onClick={() => handleRemoveBtn(field.id)}
              ariaLabel={`${name}-remove-button-${index}`}
            />
          </div>
        );
      })}

      {entryName && (
        <div
          key={entryId}
          className="custom-field-array-wrapper custom-field-array-entry__field"
          data-testid={`${name}-entry-field`}
          onBlurCapture={trimEntry}
        >
          <Field
            dataTestId={`${name}-entry-input`}
            controlId={entryId}
            name={entryName}
            label={entryFieldPlaceholder}
            validate={entryValidators}
            defaultValue=""
            showResetButton={showResetButton}
            customResetAction={resetFieldArrayValues}
            alwaysShowMask={false}
            disabled={disabled}
            isFieldArray
          />
          <CustomButton
            dataTestId={`${name}-add-btn`}
            text=""
            icon={<PlusAddButton />}
            iconPlacement="center"
            variant=""
            className="custom-field-array-add-button"
            disabled={disabled}
            onClick={handleAddBtn}
            ariaLabel={`${name}-add-button`}
          />
        </div>
      )}

      {deletedFields.map((field, index) => (
        <div
          key={field.id}
          className="custom-field-array-wrapper mb-3 restore-field"
          ref={(element) => {
            restoreFieldRefs.current[field.id] = element;
          }}
          data-testid={`${name}-restore-field-${index}`}
        >
          <Field
            dataTestId={`${name}-restore-input-${index}`}
            label={messages.edit_settings_label_restore + label.toLowerCase()}
            name={`missing_${name}_${field.id}`}
            defaultValue={field.value}
            disabled
          />
          <CustomButton
            dataTestId={`${name}-restore-btn-${index}`}
            text={`${messages.edit_settings_btn_restore}`}
            icon={<RestoreIcon />}
            iconPlacement="left"
            variant="link"
            className="custom-field-array-btn-restore"
            onClick={() => handleRestoreButton(field.id)}
            disabled={disabled || hasActiveValue(field.value)}
            ariaLabel={`${name}-restore-button-${index}`}
          />
        </div>
      ))}
    </>
  );
};

export default memo(CustomFieldArray);
