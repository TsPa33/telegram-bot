import {createContext,useContext} from 'react';
import {api} from './api';
export const IntakeTransport = createContext<typeof api>(api);
export const useIntakeApi = () => useContext(IntakeTransport);
