-- Classificação "treinamento" (cursos, aulas e grupos de instrução): guarda mídias e transcreve como
-- trabalho/pessoal, mas só aparece no resumo e na busca quando pedida.
-- Idempotente: só troca a regra (e trava a tabela) se ela ainda não conhece a classificação.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_constraint
        WHERE conrelid = 'chats'::regclass AND conname = 'chats_classificacao_check'
          AND pg_get_constraintdef(oid) LIKE '%treinamento%'
    ) THEN
        ALTER TABLE chats DROP CONSTRAINT IF EXISTS chats_classificacao_check;
        ALTER TABLE chats ADD CONSTRAINT chats_classificacao_check
            CHECK (classificacao IN ('a_classificar', 'trabalho', 'pessoal', 'treinamento', 'ruido', 'ignorar'));
    END IF;
END $$;
