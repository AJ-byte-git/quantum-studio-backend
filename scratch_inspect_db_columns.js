import knex from 'knex';
import config from './knexfile.js';

const db = knex(config.development);

async function check() {
  try {
    const hasCol = await db.schema.hasColumn('api_keys', 'model');
    console.log('Has "model" column:', hasCol);
    
    const info = await db('api_keys').columnInfo();
    console.log('Columns:', Object.keys(info));
    
    const migrations = await db('knex_migrations').select('*');
    console.log('Migrations in DB:', migrations.map(m => m.name));
    
  } catch (err) {
    console.error(err);
  } finally {
    await db.destroy();
  }
}

check();
