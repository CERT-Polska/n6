import { FC } from 'react';
import { ReactComponent as RightArrow } from 'images/right_arrow.svg';

interface IArrowProps {
  to: string | null;
  from: string | null;
  label: string;
  parseItem: (item: string | undefined | null) => string;
}

interface IDifferenceProps {
  added: string[] | null;
  removed: string[] | null;
  label: string;
}

const ElementsComparisonArrow: FC<IArrowProps> = ({ to, from, label, parseItem }) => {
  return (
    <>
      <div className="form-comparison-header">{`${label}: `}</div>
      <div className="form-comparison-arrow-row">
        <div>{parseItem(from)}</div>
        <div className="form-comparison-arrow">
          <RightArrow className="mx-2" />
        </div>
        <div>{parseItem(to)}</div>
      </div>
    </>
  );
};

const ElementsComparisonDifferences: FC<IDifferenceProps> = ({ added, removed, label }) => {
  return (
    <>
      <div className="form-comparison-header">{`${label}: `}</div>
      <div className="form-comparison-difference-row">
        {added?.length ? (
          <ul className="form-comparison-added">{added?.map((item, key) => <li key={key}>{item}</li>)}</ul>
        ) : null}
        {removed?.length ? (
          <ul className="form-comparison-removed">{removed?.map((item, key) => <li key={key}>{item}</li>)}</ul>
        ) : null}
      </div>
    </>
  );
};

export { ElementsComparisonArrow, ElementsComparisonDifferences };
