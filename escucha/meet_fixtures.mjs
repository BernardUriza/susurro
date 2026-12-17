// Neutral fixtures shared by the Meet filter tests: invented people, never real names (the real list is local config, see meet_filtro.mjs).
import { Filtro } from "./meet_filtro.mjs";

export const OTROS = ["alex", "sam", "robin", "pat", "dana", "casey", "lee"];
export const F = (o = {}) => new Filtro({ otros: OTROS, ...o });
